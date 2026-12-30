"""Plan, apply and verify a single SolarWinds node action per host."""
import copy
import datetime
import fnmatch
import re
import threading
import time
from http.client import HTTPException

try:
    from ansible.module_utils import site_win_restart_swis as rs
except ImportError:
    import site_win_restart_swis as rs


DURATIONS = ("30m", "1h", "2h", "4h", "8h", "12h", "24h", "72h", "until_remanage")
PICK_EMPTY = "(no SolarWinds nodes available; run SolarWinds - refresh node pick list)"
PICK_RE = re.compile(r"^N:(\d+)$")
DRY_RUN_BANNER = "DRY RUN - nothing was changed. Set 'Dry run?' to false to do it."
# site_win_restart_swis documents the values and isRelative, but not all four verb parameter names.
# Keep this empty until all four names in positional order are documented independently of the probe.
UNMANAGE_ARGUMENT_NAMES = ()
NO_REASON = "This SolarWinds takes no reason through its API. The reason stays in the AAP job."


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
    "SA-SWNODE-09": "Set solarwinds_manage_send_reason: false and run again.",
}


class Manager(rs.Manager):
    VERBS = ("Unmanage", "Remanage")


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


def _reason_signature(rows):
    if not isinstance(rows, list) or len(rows) != 5:
        return False
    names = {}
    for row in rows:
        if not isinstance(row, dict):
            return False
        pos, name = row.get("Position"), row.get("Name")
        if type(pos) is not int or not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z_]\w*", name, re.ASCII):
            return False
        names[pos] = name.lower()
    positions = sorted(names)
    if positions not in ([0, 1, 2, 3, 4], [1, 2, 3, 4, 5]):
        return False
    ordered = tuple(names[i] for i in positions)
    return (len(set(ordered)) == 5 and ordered[:4] == tuple(n.lower() for n in UNMANAGE_ARGUMENT_NAMES)
            and "reason" in ordered[4])


def _accepts_reason(client):
    # A socket timeout applies per operation. Bound the total wait too, without changing the host client's settings.
    accepted = False

    def probe():
        nonlocal accepted
        try:
            rows = reader.query("SELECT Position, Name FROM Metadata.VerbArgument "
                                "WHERE EntityName = 'Orion.Nodes' AND VerbName = 'Unmanage'", {})
            accepted = _reason_signature(rows)
        except Exception:
            accepted = False

    try:
        reader = copy.copy(client)
        reader.timeout, reader.retries = min(10, client.timeout), 0
        worker = threading.Thread(target=probe, daemon=True)
        worker.start()
        worker.join(reader.timeout)
        return not worker.is_alive() and accepted
    except Exception:
        return False  # Failure to start the optional read must not stop node management.


def manage_one(client, host, match, action, span, check, deadline, clock, tz, reason="", attempted=None):
    if match.get("picked"):
        if match.get("parse_error"):
            return failed(host, 4, match["parse_error"])
        nid = match["node_id"]
        picked_caption = match["caption"]
        if clock() > deadline:
            return failed(host, 2, "took too long - not changed", picked_caption)
        try:
            n = rs.by_id(client, nid)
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
            n = rs.by_id(client, nid)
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
            return dict(row, why="not unmanaged")
        detail = "node"
    if check:
        return dict(row, result="would", why="would %s %s" % (action, detail))
    if attempted is not None:
        attempted.add(nid)  # A picked node can also occur under a typed name, even after a failed write.
    with_reason = action == "unmanage" and bool(reason)
    if with_reason:
        args.append(reason)
    try:
        client.invoke(action.capitalize(), args)
    except (rs.sw.SwisError, HTTPException, OSError) as exc:
        if with_reason:
            try:
                back = rs.by_id(client, nid) if clock() < deadline else None
                if (back and back["node_id"] == nid and back["unmanaged"]
                        and rs.same(back, {"from": args[1], "until": until}, tz)):
                    return dict(row, result="done",
                                why="unmanaged; SolarWinds answered with an error - reason may not be kept")
            except (rs.sw.SwisError, HTTPException, OSError, ValueError, TypeError, OverflowError, AttributeError):
                pass
            return failed(host, 9, "Could not confirm unmanage with a reason", name)
        if not isinstance(exc, rs.sw.SwisError):
            raise
        return failed(host, 5, exc, name)
    why = "%sd %s" % (action, detail)
    if with_reason:
        why += " - reason sent"
    if action == "unmanage":
        why += " - to undo: run with action remanage"
    try:
        back = rs.by_id(client, nid)
    except rs.sw.SwisError as exc:
        return dict(row, result="done", why="%s (the read-back failed (%s))" % (why, exc))
    if back:
        if action == "remanage":
            # UnManaged decides: Orion may keep the old UnManageFrom / Until after a Remanage
            if not back["unmanaged"]:
                return dict(row, result="done", why=why)
        else:
            # Only the end is compared: the same start on both sides
            if rs.same({"from": args[1], "until": back["until"]}, {"from": args[1], "until": until}, tz):
                return dict(row, result="done", why=why)
            if back["unmanaged"]:
                return dict(row, result="done", why="%s (SolarWinds shows the end %s)" % (why, back["until"] or "?"))
    return failed(host, 6, "SolarWinds reports another state after %s" % action, name)


def run(client, hosts, action, duration, check, forever_days=3650, budget=300, clock=None, tz=None, picked=None,
        send_reason=False, reason="", summary=None):
    handled_nids = set()
    options = {}
    if send_reason and action == "unmanage" and not check:
        options["attempted"] = handled_nids
        cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", reason or "").strip()[:200].rstrip()
        if cleaned:
            if _accepts_reason(client):
                options["reason"] = cleaned
            elif summary is not None:
                summary["reason_notice"] = NO_REASON
    clock = clock or (lambda: datetime.datetime.now(rs.U))
    start = clock()
    deadline = start + datetime.timedelta(seconds=budget)
    span = duration_delta(duration, forever_days)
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
                                     action, span, check, deadline, clock, tz, **options)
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
        out.append(manage_one(client, h, m, action, span, check, deadline, clock, tz, **options))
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
