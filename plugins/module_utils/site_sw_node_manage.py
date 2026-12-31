"""Plan, apply and verify a single SolarWinds node action per host."""
import datetime
import fnmatch
import json
import re
import time

try:
    from ansible.module_utils import site_win_restart_swis as rs
except ImportError:
    import site_win_restart_swis as rs


DURATIONS = ("30m", "1h", "2h", "4h", "8h", "12h", "24h", "72h", "until_remanage")
PICK_EMPTY = "(no SolarWinds nodes available; run SolarWinds - refresh node pick list)"
PICK_RE = re.compile(r"^N:(\d+)$")
DRY_RUN_BANNER = "DRY RUN - nothing was changed. Set 'Dry run?' to false to do it."


ERROR_CODES = {
    "SA-SWNODE-01": "Supply a reason, valid options and hosts within the limit.",
    "SA-SWNODE-02": "Check the SolarWinds (manage nodes) credential, connection and time budget.",
    "SA-SWNODE-03": "Supply a unique node Caption or DNS name.",
    "SA-SWNODE-04": "Verify the node identity and run the job again.",
    "SA-SWNODE-05": "Check the account's node management rights and the node state.",
    "SA-SWNODE-06": "Inspect the node window in SolarWinds before retrying.",
    "SA-SWNODE-07": "Check the cluster name and VMware vCenter credential.",
    "SA-SWNODE-08": ("Use a credential whose type has the Injector configuration in "
                     "aap/credential_types/solarwinds_manage.yml, with those fields filled."),
    "SA-SWNODE-09": 'Check the node notes in SolarWinds or set solarwinds_manage_reason_to: "off".',
    "SA-SWNODE-10": ('set solarwinds_manage_reason_to to "off", "note" or "property" '
                     '(with a valid solarwinds_manage_reason_property name).'),
    "SA-SWNODE-11": "Check the node's notes and the account's rights to read and delete them.",
    "SA-SWNODE-12": ("Check that the node custom property exists, is a text property and that the account "
                     "has node management rights (Allow Node Management Rights)."),
}
REASON_ERROR = "SA-SWNODE-10: " + ERROR_CODES["SA-SWNODE-10"]


SWIS_HOST = r"(?![.]{1,2}[:/])[A-Za-z0-9_.-]+(?::[0-9]{1,5})?"
# The URI SolarWinds returns for a created note; anything else is not proof
NOTE_URI = re.compile(r"swis://" + SWIS_HOST + r"/Orion/Orion\.NodeNotes/NodeNoteID=[1-9][0-9]*\Z")
NODE_URI = re.compile(r"swis://" + SWIS_HOST + r"/Orion/Orion\.Nodes/NodeID=([1-9][0-9]*)\Z")
PROP_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
PROP_QUERY = ("SELECT N.NodeID, N.Uri, N.UnManaged, N.UnManageUntil, N.CustomProperties.[%s] AS Reason "
              "FROM Orion.Nodes N WHERE N.NodeID = @id")
# The only end times a note may rest on: whole seconds, Z or no zone, never an offset
PLAIN_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.0+)?Z?\Z")   # ASCII digits only
NOTE_PREFIX = "Unmanaged until %s by AAP job%s: "
NOTE_MATCH = re.compile(NOTE_PREFIX % (r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)", r"(?: [0-9]{1,18})?"))
NOTE_QUERY = "SELECT NodeNoteID, NodeID, Note, Uri FROM Orion.NodeNotes WHERE NodeID = @id"


def validate_reason(reason_to, reason_property=""):
    if not isinstance(reason_to, str) or reason_to not in ("off", "note", "property"):
        raise ValueError(REASON_ERROR)
    if reason_to == "property" and (not isinstance(reason_property, str) or not PROP_NAME.fullmatch(reason_property)):
        raise ValueError(REASON_ERROR)


def _note_created(response):
    if response.status not in (200, 201):
        return False
    # HTTPResponse.length is the remaining Content-Length before the read.
    length = getattr(response, "length", None)
    body = response.read(4096)
    if isinstance(length, int) and len(body) != length:
        return False
    if len(body) >= 4096 and length != 4096:
        return False  # Cannot prove the body ended without reading another byte.
    try:
        uri = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    return isinstance(uri, str) and bool(NOTE_URI.match(uri))


def _read_back(client, nid):
    """The released read-back (the query of rs.by_id) -> (node, the row as SolarWinds sent it)."""
    for row in client.query("SELECT %s FROM Orion.Nodes WHERE NodeID = @id" % rs.FIELDS, {"id": int(nid)}):
        return rs._node(row), row
    return None, None


def _window_proven(raw, nid, until, how, tz):
    """A note needs SolarWinds' own word, taken from the row as sent (nothing coerced): this node's number, UnManaged a
    real true, and an end that is to the second the one asked for. Anything else: no note."""
    try:
        node, text = raw.get("NodeID"), raw.get("UnManageUntil")
        if raw.get("UnManaged") is not True or type(node) is not int or node != nid:
            return False
        if not isinstance(text, str) or not PLAIN_TIME.match(text):
            return False
        end = rs.parse(text, tz if how == "local" else None)
        if end is None or end != rs.parse(until):
            return False
        if how == "local":
            # A local time that exists twice (clocks set back) or never (set forward) names no single moment
            wall = datetime.datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
            local = wall.replace(tzinfo=tz)
            if local.utcoffset() != local.replace(fold=1).utcoffset() or end.astimezone(tz).replace(tzinfo=None) != wall:
                return False
        return True
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False     # no proof, no note; the host's own result is untouched


class Manager(rs.Manager):
    VERBS = ("Unmanage", "Remanage")

    def __init__(self, url, user, password, *args, **kwargs):
        super().__init__(url, user, password, *args, **kwargs)
        self.user = user

    def create(self, entity, properties):
        """Post a node note once. The response body and any returned URI stay private."""
        if entity != "Orion.NodeNotes":
            raise ValueError("only Orion.NodeNotes may be created")
        req = rs.Request(self.url + "/SolarWinds/InformationService/v3/Json/Create/" + entity,
                         data=json.dumps(properties).encode("utf-8"),
                         headers={"Content-Type": "application/json", "Accept": "application/json",
                                  "Authorization": self._auth})
        self.calls += 1
        try:
            response = self.opener.open(req, timeout=self.timeout)
            try:
                if _note_created(response):
                    return True
            finally:
                response.close()
        except rs.HTTPError as exc:
            exc.close()
            if 400 <= exc.code < 500:
                raise rs.sw.SwisError("node note not written", "note_refused")
            raise rs.sw.SwisError("node note state unknown", "http")
        except (rs.URLError, OSError) as exc:
            raise rs.sw.SwisError("node note state unknown", rs.sw.kind_of(exc))
        raise rs.sw.SwisError("node note state unknown", "http")

    def delete(self, uri):
        if not isinstance(uri, str) or not NOTE_URI.fullmatch(uri):
            raise ValueError("only a node note URI may be deleted")
        req = rs.Request(self.url + "/SolarWinds/InformationService/v3/Json/" + uri, method="DELETE",
                         headers={"Authorization": self._auth, "Accept": "application/json"})
        self.calls += 1
        try:
            response = self.opener.open(req, timeout=self.timeout)
        except rs.HTTPError as exc:
            exc.close()
            return False
        try:
            return response.status in (200, 204)
        finally:
            response.close()

    def update_property(self, uri, name, value):
        """Post one node custom property value once. Response body and URI stay private."""
        if not isinstance(uri, str) or not NODE_URI.fullmatch(uri):
            raise ValueError("only a node URI may be updated")
        if not isinstance(name, str) or not PROP_NAME.fullmatch(name):
            raise ValueError("invalid node custom property name")
        if not isinstance(value, str):
            raise ValueError("node custom property value must be text")
        req = rs.Request(self.url + "/SolarWinds/InformationService/v3/Json/" + uri + "/CustomProperties",
                         data=json.dumps({name: value}).encode("utf-8"),
                         headers={"Content-Type": "application/json", "Accept": "application/json",
                                  "Authorization": self._auth})
        self.calls += 1
        try:
            response = self.opener.open(req, timeout=self.timeout)
            try:
                if response.status in (200, 201, 204):
                    return True
            finally:
                response.close()
        except rs.HTTPError as exc:
            exc.close()
            if exc.code == 400:
                raise rs.sw.SwisError("node custom property not updated", "prop_refused")
            raise rs.sw.SwisError("node custom property state unknown", "http")
        except (rs.URLError, OSError) as exc:
            raise rs.sw.SwisError("node custom property state unknown", rs.sw.kind_of(exc))
        raise rs.sw.SwisError("node custom property state unknown", "http")


def failed(host, number, detail, name=""):
    code = "SA-SWNODE-%02d" % number
    why = "%s: %s. Fix: %s" % (code, " ".join(str(detail).split()).rstrip("."), ERROR_CODES[code])
    return dict(host=host, node=name, result="failed", code=code, why=why)


def duration_delta(duration, forever_days=3650):
    if duration == "until_remanage":
        return datetime.timedelta(days=int(forever_days))
    if isinstance(duration, str) and duration.endswith("m") and duration[:-1].isdigit():
        return datetime.timedelta(minutes=int(duration[:-1]))
    if isinstance(duration, str) and duration.endswith("h") and duration[:-1].isdigit():
        return datetime.timedelta(hours=int(duration[:-1]))
    raise ValueError("unsupported duration: %r" % (duration,))


def format_pick(row):
    nid = int(row["NodeID"])
    caption = str(row.get("Caption") or "").strip()
    ip = str(row.get("IPAddress") or "").strip()
    return "%s | %s | N:%d" % (caption, ip, nid)


def parse_pick(text):
    """Parse '<Caption> | <IP> | N:<NodeID>' -> {'caption', 'ip', 'node_id'} or raise ValueError."""
    raw = str(text or "").strip()
    parts = raw.rsplit(" | ", 2)
    if len(parts) != 3:
        raise ValueError("invalid picked node format (expected '<Caption> | <IP> | N:<NodeID>')")
    caption, ip, tok = parts
    m = PICK_RE.fullmatch(tok.strip())
    if not m or not caption.strip():
        raise ValueError("invalid picked node format (expected '<Caption> | <IP> | N:<NodeID>')")
    return {"caption": caption.strip(), "ip": ip.strip(), "node_id": int(m.group(1))}


def filter_and_cap_picks(rows, where_names=None, max_choices=1000):
    """Filter Orion.Nodes rows by name patterns, sort stably, format picks and cap."""
    patterns = [str(p).strip().lower() for p in (where_names or []) if str(p).strip()]
    cap = max(1, int(max_choices))
    seen, kept = set(), []
    filtered_out = skipped_blank = 0
    for row in rows or []:
        if row.get("NodeID") is None:
            continue
        nid = int(row["NodeID"])
        if nid in seen:
            continue
        seen.add(nid)
        caption = str(row.get("Caption") or "").strip()
        if not caption:
            skipped_blank += 1
            continue
        dns = str(row.get("DNS") or "").strip()
        ip = str(row.get("IPAddress") or "").strip()
        if patterns:
            names = [x.lower() for x in (caption, dns) if x]
            if not any(fnmatch.fnmatchcase(n, p) for n in names for p in patterns):
                filtered_out += 1
                continue
        kept.append((caption.lower(), ip.lower(), nid, format_pick(row)))
    kept.sort(key=lambda item: item[:3])
    choices = [item[3] for item in kept[:cap]]
    left_out = max(0, len(kept) - len(choices))
    return {"choices": choices, "total": len(kept), "left_out": left_out,
            "filtered_out": filtered_out, "skipped_blank": skipped_blank}


def _managed_row(row, raw, nid, managed):
    # Keep one proven row per node for cleanup after all host actions.
    if (managed is not None and raw.get("UnManaged") is False
            and type(raw.get("NodeID")) is int and raw["NodeID"] == nid):
        managed.setdefault(nid, row)
    return row


def manage_one(client, host, match, action, span, check, deadline, clock, tz, windows=None, managed=None):
    if match.get("picked"):
        if match.get("parse_error"):
            return failed(host, 4, match["parse_error"])
        nid = match["node_id"]
        picked_caption = match["caption"]
        if clock() > deadline:
            return failed(host, 2, "took too long - not changed", picked_caption)
        try:
            n, raw = _read_back(client, nid) if managed is not None else (rs.by_id(client, nid), None)
        except rs.sw.SwisError as exc:
            return failed(host, 2, exc, picked_caption)
        if not n:
            return failed(host, 4, "the picked node N:%d disappeared (run SolarWinds - refresh node pick list)" % nid, picked_caption)
        if str(n["name"]).strip() != str(picked_caption).strip():
            return failed(host, 4, "node N:%d Caption changed from '%s' to '%s' (run SolarWinds - refresh node pick list)"
                          % (nid, picked_caption, n["name"]), n["name"])
        name = n["name"] or n["dns"]
    else:
        n = match["node"]
        if clock() > deadline:
            return failed(host, 2, "took too long - not changed")
        if n is None:
            return failed(host, 3, match["why"])
        nid = n["node_id"]
        name = n["name"] or n["dns"]
        try:
            n, raw = _read_back(client, nid) if managed is not None else (rs.by_id(client, nid), None)
        except rs.sw.SwisError as exc:
            return failed(host, 2, exc, name)
        why = rs.same_node(n, match["name"], match["fqdn"]) if n else "the matched node disappeared"
        if why:
            return failed(host, 4, why, name)
    now = clock()
    if now > deadline:
        return failed(host, 2, "took too long - not changed", name)
    row = dict(host=host, node=n["name"] or n["dns"], code="", result="unchanged")
    existing = rs.has_window(n, now, tz)
    args = ["N:%d" % nid]
    if action == "unmanage":
        until = rs.stamp(now + span)
        end = rs.parse(n["until"], tz)        # a naive SWIS time: the site's zone
        if n["unmanaged"] and (end is None or end >= rs.parse(until)):
            return dict(row, why="already unmanaged until %s - left as it is" % (n["until"] or "?"))
        args.extend([rs.stamp(now), until, False])
        window_text = rs.shown({"from": args[1], "until": until}, tz)
        detail = "until %s (%s)" % (until, window_text)
        if existing:
            detail += " (was %s)" % rs.shown_raw(n)
    else:
        if not existing:
            return _managed_row(dict(row, why="not unmanaged"), raw, nid, managed)
        detail = "node"
    if check:
        return dict(row, result="would", why="would %s %s" % (action, detail))
    try:
        client.invoke(action.capitalize(), args)
    except rs.sw.SwisError as exc:
        return failed(host, 5, exc, name)
    why = "%sd %s" % (action, detail)
    if action == "unmanage":
        why += " - to undo: run with action remanage"
    try:
        back, raw = _read_back(client, nid)
    except rs.sw.SwisError as exc:
        return dict(row, result="done", why="%s (the read-back failed (%s))" % (why, exc))
    if back:
        if action == "remanage":
            # UnManaged decides: Orion may keep the old UnManageFrom / Until after a Remanage
            if not back["unmanaged"]:
                return _managed_row(dict(row, result="done", why=why), raw, nid, managed)
        else:
            # Only the end is compared: the same start on both sides
            how = rs.same({"from": args[1], "until": back["until"]}, {"from": args[1], "until": until}, tz)
            if how:
                if windows is not None and _window_proven(raw, nid, until, how, tz):
                    windows[host] = (nid, until, how)
                return dict(row, result="done", why=why)
            if back["unmanaged"]:
                return dict(row, result="done", why="%s (SolarWinds shows the end %s)" % (why, back["until"] or "?"))
    return failed(host, 6, "SolarWinds reports another state after %s" % action, name)


def _write_note(client, nid, until, job, reason, now, remaining):
    text = (NOTE_PREFIX + "%s") % (until, job, reason)
    timeout = client.timeout
    try:
        client.timeout = min(timeout, remaining)
        client.create("Orion.NodeNotes", dict(NodeID=int(nid), AccountID=client.user,
                                              TimeStamp=rs.stamp(now), Note=text[:500].rstrip()))
    except rs.sw.SwisError as exc:
        return "not_written" if exc.kind == "note_refused" else "unknown"
    except Exception:  # A broken reply must never undo a completed host result.
        return "unknown"
    finally:
        client.timeout = timeout
    return "written"


NOTE_MESSAGES = {
    "written": "reason written as a node note",
    "not_written": "node note not written (SA-SWNODE-09)",
    "unknown": "node note state unknown - look at the node in SolarWinds (SA-SWNODE-09)",
    "skipped": "node note skipped, no time left in this run",
    "not_confirmed": "node note not written - SolarWinds did not confirm this window",
}


REMOVAL_MESSAGES = {
    "none": "no reason note of this job on the node",
    "skipped": "reason note removal skipped, no time left in this run",
    "not_removed": "reason notes could not be removed (SA-SWNODE-11)",
    "more_remain": "more remain",
}


def note_summary(counts, action="unmanage"):
    keys = ("removed", *REMOVAL_MESSAGES) if action == "remanage" else NOTE_MESSAGES
    return "Node notes: " + ", ".join("%s %d" % (key.replace("_", " "), counts.get(key, 0))
                                      for key in keys)


def clean_reason(reason):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", reason or "").strip()


def _notes(client, rows, windows, reason, job_id, deadline, clock):
    counts = {}
    reason = clean_reason(reason)
    if not reason:
        return counts
    job = " " + str(job_id) if re.fullmatch(r"[0-9]{1,18}", str(job_id)) else ""  # longer would cut the note text
    stopped = False
    for row in rows:
        if row["result"] == "would":
            row["why"] += " ; would write the reason as a node note"
        if row["result"] != "done":
            continue
        window = windows.pop(row["host"], None)
        if window is None:
            outcome = "not_confirmed"
        elif stopped:
            outcome = "skipped"
        else:
            nid, until, _how = window
            now = clock()
            remaining = (deadline - now).total_seconds()
            if remaining < 3:
                stopped = True
                outcome = "skipped"
            else:
                outcome = _write_note(client, nid, until, job, reason, now, remaining)
        row["why"] += " ; " + NOTE_MESSAGES[outcome]
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def _our_note(row, nid):
    if not isinstance(row, dict):
        return False
    note_id, node = row.get("NodeNoteID"), row.get("NodeID")
    if type(note_id) is not int or note_id < 1 or type(node) is not int or node != nid:
        return False
    text, uri = row.get("Note"), row.get("Uri")
    match = isinstance(text, str) and NOTE_MATCH.match(text)
    return bool(match and rs.parse(match.group(1)) and isinstance(uri, str) and NOTE_URI.fullmatch(uri)
                and uri.endswith("=" + str(note_id)))


def _remove_for_node(client, nid, deadline, clock):
    def time_left():
        remaining = (deadline - clock()).total_seconds()
        if remaining < 3:
            return False
        client.timeout = min(timeout, remaining)
        return True

    removed = set()
    timeout, retries = getattr(client, "timeout", 30), getattr(client, "retries", 0)
    try:
        if not time_left():
            return 0, "skipped"
        client.retries = 0  # One query even if the client normally retries timeouts.
        notes = client.query(NOTE_QUERY, {"id": nid})
        if not isinstance(notes, list):
            return 0, "not_removed"
        for note in notes:
            if not _our_note(note, nid) or note["NodeNoteID"] in removed:
                continue
            if len(removed) == 20:
                return 20, "more_remain"
            if not time_left():
                return len(removed), "skipped"
            if client.delete(note["Uri"]) is not True:
                return len(removed), "not_removed"
            removed.add(note["NodeNoteID"])
        return len(removed), None if removed else "none"
    except Exception:  # Never expose a note or change the host result on a broken reply.
        return len(removed), "not_removed"
    finally:
        client.timeout, client.retries = timeout, retries


def _remove_notes(client, managed, deadline, clock):
    counts = {"removed": 0}
    for nid, row in managed.items():
        removed, outcome = _remove_for_node(client, nid, deadline, clock)
        if removed:
            counts["removed"] += removed
            row["why"] += " ; removed %d reason note%s" % (removed, "" if removed == 1 else "s")
        if outcome:
            counts[outcome] = counts.get(outcome, 0) + 1
            row["why"] += " ; " + REMOVAL_MESSAGES[outcome]
    return counts


PROP_UNMANAGE_KEYS = ("written", "not_written", "unknown", "skipped", "not_confirmed")
PROP_REMANAGE_KEYS = ("removed", "kept", "again", "none", "skipped", "not_removed", "unknown")


def _prop_message(name, outcome):
    return {
        "written": "reason written to property %s" % name,
        "not_written": "reason property %s not written (SA-SWNODE-12)" % name,
        "unknown": "reason property %s state unknown - look at the node in SolarWinds (SA-SWNODE-12)" % name,
        "skipped": "reason property %s skipped, no time left in this run" % name,
        "not_confirmed": "reason property %s not written - SolarWinds did not confirm this window" % name,
    }[outcome]


def _prop_removal_message(name, outcome):
    return {
        "removed": "cleared reason from property %s" % name,
        "kept": "reason property %s holds other text - left as it is" % name,
        "again": "reason property %s left as it is - the node is unmanaged again" % name,
        "none": "no reason of this job in property %s" % name,
        "skipped": "reason property %s clear skipped, no time left in this run" % name,
        "not_removed": "reason property %s could not be cleared (SA-SWNODE-12)" % name,
        "unknown": "reason property %s clear state unknown - look at the node in SolarWinds (SA-SWNODE-12)" % name,
    }[outcome]


def property_summary(name, counts, action="unmanage"):
    keys = PROP_REMANAGE_KEYS if action == "remanage" else PROP_UNMANAGE_KEYS
    return "Reason property %s: " % name + ", ".join("%s %d" % (key.replace("_", " "), counts.get(key, 0))
                                                     for key in keys)


def _valid_prop_row(rows, nid):
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    node = row.get("NodeID")
    if type(node) is not int or node != nid or "Reason" not in row:
        return None
    uri = row.get("Uri")
    match = isinstance(uri, str) and NODE_URI.fullmatch(uri)
    if not match or match.group(1) != str(nid):
        return None
    return row


def _our_reason_text(text):
    if not isinstance(text, str):
        return False
    match = NOTE_MATCH.match(text)
    return bool(match and rs.parse(match.group(1)))


def _write_property_for_node(client, prop_name, nid, until, how, job, reason, deadline, clock, tz):
    def time_left():
        remaining = (deadline - clock()).total_seconds()
        if remaining < 3:
            return False
        client.timeout = min(timeout, remaining)
        return True

    timeout, retries = getattr(client, "timeout", 30), getattr(client, "retries", 0)
    try:
        client.retries = 0
        if not time_left():
            return "skipped", False, True
        try:
            prop_row = _valid_prop_row(client.query(PROP_QUERY % prop_name, {"id": int(nid)}), nid)
        except Exception:
            return "not_written", False, False
        if prop_row is None:
            return "not_written", False, False
        # Another job may have set its own window since: its reason is not ours to replace. Read the time the way
        # the first answer proved it: 12:00 is another end in UTC than in local time
        if not _window_proven(prop_row, nid, until, how, tz):
            return "not_confirmed", False, False
        old_raw = prop_row["Reason"]
        replaced = isinstance(old_raw, str) and bool(old_raw.strip())
        prefix = NOTE_PREFIX % (until, job)
        text = (prefix + reason)[:500].rstrip()
        if not time_left():
            return "skipped", False, True
        try:
            client.update_property(prop_row["Uri"], prop_name, text)
        except rs.sw.SwisError as exc:
            return ("not_written" if exc.kind == "prop_refused" else "unknown"), False, False
        except Exception:
            return "unknown", False, False
        if not time_left():
            return "unknown", False, True
        try:
            back_row = _valid_prop_row(client.query(PROP_QUERY % prop_name, {"id": int(nid)}), nid)
        except Exception:
            return "unknown", False, False
        if back_row is None:
            return "unknown", False, False
        back_val = back_row["Reason"]
        if isinstance(back_val, str) and len(back_val) > len(prefix) and text.startswith(back_val):
            return "written", replaced, False
        return "unknown", False, False
    finally:
        client.timeout, client.retries = timeout, retries


def _write_properties(client, rows, windows, prop_name, reason, job_id, deadline, clock, tz):
    counts = {}
    reason = clean_reason(reason)
    if not reason:
        return counts
    job = " " + str(job_id) if re.fullmatch(r"[0-9]{1,18}", str(job_id)) else ""
    stopped = False
    for row in rows:
        if row["result"] == "would":
            row["why"] += " ; would write the reason to %s" % prop_name
        if row["result"] != "done":
            continue
        window = windows.pop(row["host"], None)
        replaced = False
        if window is None:
            outcome = "not_confirmed"
        elif stopped:
            outcome = "skipped"
        else:
            nid, until, how = window
            outcome, replaced, stopped = _write_property_for_node(
                client, prop_name, nid, until, how, job, reason, deadline, clock, tz)
        row["why"] += " ; " + _prop_message(prop_name, outcome)
        if outcome == "written" and replaced:
            row["why"] += " ; replaced earlier text"      # never the text itself: it may hold a login
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def _clear_property_for_node(client, prop_name, nid, deadline, clock):
    def time_left():
        remaining = (deadline - clock()).total_seconds()
        if remaining < 3:
            return False
        client.timeout = min(timeout, remaining)
        return True

    timeout, retries = getattr(client, "timeout", 30), getattr(client, "retries", 0)
    try:
        client.retries = 0
        if not time_left():
            return "skipped", True
        try:
            prop_row = _valid_prop_row(client.query(PROP_QUERY % prop_name, {"id": int(nid)}), nid)
        except Exception:
            return "not_removed", False
        if prop_row is None:
            return "not_removed", False
        val = prop_row["Reason"]
        if val is None or val == "":
            return "none", False
        if not _our_reason_text(val):
            return "kept", False
        if prop_row.get("UnManaged") is not False:
            return "again", False
        if not time_left():
            return "skipped", True
        try:
            client.update_property(prop_row["Uri"], prop_name, "")
        except rs.sw.SwisError as exc:
            return ("not_removed" if exc.kind == "prop_refused" else "unknown"), False
        except Exception:
            return "unknown", False
        if not time_left():
            return "unknown", True
        try:
            back_row = _valid_prop_row(client.query(PROP_QUERY % prop_name, {"id": int(nid)}), nid)
        except Exception:
            return "unknown", False
        if back_row is None:
            return "unknown", False
        if back_row["Reason"] in (None, ""):
            return "removed", False
        return "unknown", False
    finally:
        client.timeout, client.retries = timeout, retries


def _clear_properties(client, managed, prop_name, deadline, clock):
    counts = {}
    stopped = False
    for nid, row in managed.items():
        if stopped:
            outcome = "skipped"
        else:
            outcome, stopped = _clear_property_for_node(client, prop_name, nid, deadline, clock)
        row["why"] += " ; " + _prop_removal_message(prop_name, outcome)
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def run(client, hosts, action, duration, check, forever_days=3650, budget=300, clock=None, tz=None, picked=None,
        reason_to="off", reason="", job_id="", summary=None, reason_property=""):
    validate_reason(reason_to, reason_property)
    clock = clock or (lambda: datetime.datetime.now(rs.U))
    start = clock()
    deadline = start + datetime.timedelta(seconds=budget)
    span = duration_delta(duration, forever_days)
    windows = {} if reason_to in ("note", "property") and action == "unmanage" else None
    remove = reason_to in ("note", "property") and action == "remanage"
    managed = {} if remove and not check else None
    rows = _run_hosts(client, hosts, action, span, check, deadline, clock, tz, picked, windows, managed)
    if reason_to == "note":
        if windows is not None:
            counts = _notes(client, rows, windows, reason, job_id, deadline, clock)
            if summary is not None:
                summary["reason_notice"] = note_summary(counts)
        elif remove:
            if check:
                for row in rows:
                    if row["result"] == "would":
                        row["why"] += " ; would remove this job's reason notes"
            counts = {} if check else _remove_notes(client, managed, deadline, clock)
            if summary is not None:
                summary["reason_notice"] = note_summary(counts, action)
    elif reason_to == "property":
        if windows is not None:
            counts = _write_properties(client, rows, windows, reason_property, reason, job_id, deadline, clock, tz)
            if summary is not None:
                summary["reason_notice"] = property_summary(reason_property, counts)
        elif remove:
            if check:
                for row in rows:
                    if row["result"] == "would":
                        row["why"] += " ; would clear this job's reason from %s" % reason_property
            counts = {} if check else _clear_properties(client, managed, reason_property, deadline, clock)
            if summary is not None:
                summary["reason_notice"] = property_summary(reason_property, counts, action)
    return rows


def _run_hosts(client, hosts, action, span, check, deadline, clock, tz, picked, windows, managed):
    picked_set = set(str(p).strip() for p in (picked or []) if str(p).strip() and str(p).strip() != PICK_EMPTY)
    typed_hosts = [h for h in hosts if str(h).strip() not in picked_set]
    matches = {}
    if typed_hosts:
        try:
            matches = rs.find(client, [{"host": h} for h in typed_hosts], deadline, clock)
        except rs.sw.SwisError as exc:
            if not picked_set:
                return [failed(h, 2, exc) for h in hosts]
            for h in typed_hosts:
                matches[h] = {"typed_error": exc}
    out = []
    handled_nids = set()
    results = {}
    for h in hosts:
        hs = str(h).strip()
        if hs in picked_set:
            try:
                p = parse_pick(hs)
                nid = p["node_id"]
                if nid in handled_nids:
                    results[h] = dict(host=h, node=p["caption"], code="", result="unchanged",
                                      why="already handled as node N:%d" % nid)
                else:
                    row = manage_one(client, h, {"picked": True, "node_id": nid, "caption": p["caption"]},
                                     action, span, check, deadline, clock, tz, windows, managed)
                    if row.get("result") in ("done", "would", "unchanged"):
                        handled_nids.add(nid)
                    results[h] = row
            except ValueError as exc:
                results[h] = failed(h, 4, exc)
    for h in hosts:
        if h in results:
            out.append(results[h])
            continue
        m = matches[h]
        if "typed_error" in m:
            out.append(failed(h, 2, m["typed_error"]))
            continue
        if m.get("node") and m["node"]["node_id"] in handled_nids:
            nid = m["node"]["node_id"]
            out.append(dict(host=h, node=m["node"]["name"] or m["node"]["dns"], code="", result="unchanged",
                            why="already handled by picked node N:%d" % nid))
            continue
        out.append(manage_one(client, h, m, action, span, check, deadline, clock, tz, windows, managed))
    return out


def _cap_timeout(client, deadline_mono, mono, max_timeout):
    rem = deadline_mono - mono()
    if rem <= 0.1:
        return False
    client.timeout = max(0.5, min(float(max_timeout), rem))
    return True


def patch_unmanage(client, host, fqdn="", ip="", minutes=120, timeout=20, clock=None, mono=None, tz=None):
    """Unmanage one host's SolarWinds node for patching. Never touches an existing window, never raises."""
    clock = clock or (lambda: datetime.datetime.now(rs.U))
    mono = mono or time.monotonic
    max_t = max(1, int(timeout))
    deadline = mono() + max_t
    base = {"status": "error", "host": host, "node_id": None, "node": "", "match_name": "", "fqdn": fqdn,
            "from": "", "until": "", "tz_text": "", "owner": False, "remanaged": False, "text": "", "warning": ""}
    if not _cap_timeout(client, deadline, mono, max_t):
        return dict(base, warning="SolarWinds: timed out after %ds - not unmanaged" % max_t)
    try:
        found = rs.find(client, [{"host": host, "fqdn": fqdn, "ip": ip}], clock() + datetime.timedelta(seconds=max_t), clock)
    except rs.sw.SwisError as exc:
        return dict(base, warning="SolarWinds: lookup failed (%s) - patching continues" % exc)
    f = found.get(host) or {}
    if not f.get("node"):
        return dict(base, status="not_found",
                    warning="SolarWinds: %s - not unmanaged" % (f.get("why") or "no match"))
    nid = f["node"]["node_id"]
    name = f["node"]["name"] or f["node"]["dns"]
    base.update(node_id=nid, node=name, match_name=f.get("name") or "", fqdn=f.get("fqdn") or fqdn)
    if not _cap_timeout(client, deadline, mono, max_t):
        return dict(base, warning="SolarWinds: timed out after %ds before write - not unmanaged" % max_t)
    try:
        n = rs.by_id(client, nid)
    except rs.sw.SwisError as exc:
        return dict(base, warning="SolarWinds: node read failed (%s) - not unmanaged" % exc)
    if not n:
        return dict(base, warning="SolarWinds: node N:%d disappeared - not unmanaged" % nid)
    why = rs.same_node(n, base["match_name"], base["fqdn"])
    if why:
        return dict(base, warning="SolarWinds: %s - not unmanaged" % why)
    now = clock()
    if rs.has_window(n, now, tz):
        return dict(base, status="existing",
                    text="SolarWinds: node %s (N:%d) already has an unmanage window (%s) - left as it is"
                         % (name, nid, rs.shown_raw(rs.node_window(n))))
    from_utc = rs.stamp(now)
    until_utc = rs.stamp(now + datetime.timedelta(minutes=max(1, int(minutes))))
    tz_text = rs.shown({"from": from_utc, "until": until_utc}, tz)
    if not _cap_timeout(client, deadline, mono, max_t):
        return dict(base, warning="SolarWinds: timed out after %ds before write - not unmanaged" % max_t)
    try:
        client.invoke("Unmanage", ["N:%d" % nid, from_utc, until_utc, False])
    except rs.sw.SwisError as exc:
        # The answer may be lost after SolarWinds took the window: patch_remanage looks for exactly this window.
        out = dict(base, status="unmanage_unsure", owner=True, tz_text=tz_text,
                   warning="SolarWinds: unmanage failed (%s) - patching continues" % exc)
        out["from"], out["until"] = from_utc, until_utc
        return out
    state = dict(base, status="unmanaged", owner=True, tz_text=tz_text,
                 text="SolarWinds: node %s (N:%d) unmanaged %s" % (name, nid, tz_text))
    state["from"] = from_utc
    state["until"] = until_utc
    if _cap_timeout(client, deadline, mono, max_t):
        try:
            back = rs.by_id(client, nid)
        except rs.sw.SwisError as exc:
            state["warning"] = "SolarWinds: unmanaged %s, but read-back failed (%s)" % (tz_text, exc)
        else:
            if back:
                if not rs.same({"from": from_utc, "until": back["until"]}, {"from": from_utc, "until": until_utc}, tz):
                    if back["unmanaged"]:
                        state["warning"] = ("SolarWinds: unmanaged %s, but SolarWinds shows the end %s"
                                            % (tz_text, back["until"] or "?"))
                    else:
                        state["warning"] = "SolarWinds: Unmanage ran for %s, but node still shows managed" % name
    return state


def patch_remanage(client, state, timeout=20, clock=None, mono=None, tz=None, reason=""):
    """Re-manage only a window created by this patch run. Never shortens or removes another window."""
    clock = clock or (lambda: datetime.datetime.now(rs.U))
    mono = mono or time.monotonic
    st = dict(state or {})
    if not st.get("owner") or st.get("remanaged"):
        return st
    nid = int(st["node_id"])
    name = st.get("node") or ("N:%d" % nid)
    max_t = max(1, int(timeout))
    deadline = mono() + max_t
    ends = st.get("tz_text") or st.get("until") or "?"
    if not _cap_timeout(client, deadline, mono, max_t):
        return dict(st, status="remanage_error", remanaged=False,
                    warning="SolarWinds: timed out after %ds before re-manage - check %s (N:%d, ends %s)" % (max_t, name, nid, ends))
    try:
        n = rs.by_id(client, nid)
    except rs.sw.SwisError as exc:
        return dict(st, status="remanage_error", remanaged=False,
                    warning="SolarWinds: could not read %s (N:%d) before re-manage (%s) - window ends %s" % (name, nid, exc, ends))
    if not n:
        return dict(st, status="remanage_error", remanaged=False,
                    warning="SolarWinds: node %s (N:%d) disappeared before re-manage" % (name, nid))
    why = rs.same_node(n, st.get("match_name", ""), st.get("fqdn", ""))
    if why:
        return dict(st, status="remanage_error", remanaged=False,
                    warning="SolarWinds: %s - not re-managed (window ends %s)" % (why, ends))
    now = clock()
    if not rs.has_window(n, now, tz):
        if st.get("status") == "unmanage_unsure":
            return dict(st, status="error", owner=False)
        return dict(st, status="already_managed", remanaged=True, warning="",
                    text="SolarWinds: node %s (N:%d) is already managed" % (name, nid))
    ours = {"from": st.get("from", ""), "until": st.get("until", "")}
    if not rs.same(rs.node_window(n), ours, tz):
        return dict(st, status="window_changed", remanaged=False,
                    warning="SolarWinds: node %s (N:%d) window changed (%s) - left as it is"
                            % (name, nid, rs.shown_raw(rs.node_window(n))))
    if not _cap_timeout(client, deadline, mono, max_t):
        return dict(st, status="remanage_error", remanaged=False,
                    warning="SolarWinds: timed out after %ds before re-manage - check %s (N:%d, ends %s)" % (max_t, name, nid, ends))
    try:
        client.invoke("Remanage", ["N:%d" % nid])
    except rs.sw.SwisError as exc:
        return dict(st, status="remanage_error", remanaged=False,
                    warning="SolarWinds: re-manage failed for %s (%s) - window ends %s" % (name, exc, ends))
    note = " (%s)" % reason if reason else ""
    out = dict(st, status="remanaged", remanaged=True, warning="",
               text="SolarWinds: node %s (N:%d) re-managed%s" % (name, nid, note))
    if _cap_timeout(client, deadline, mono, max_t):
        try:
            back = rs.by_id(client, nid)
        except rs.sw.SwisError as exc:
            out["warning"] = "SolarWinds: re-managed %s, but read-back failed (%s)" % (name, exc)
        else:
            if back and back["unmanaged"]:
                out["warning"] = "SolarWinds: Remanage ran for %s, but node still shows unmanaged" % name
    return out
