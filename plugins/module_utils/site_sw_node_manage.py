"""Plan, apply and verify a single SolarWinds node action per host."""
import datetime

try:
    from ansible.module_utils import site_win_restart_swis as rs
except ImportError:
    import site_win_restart_swis as rs


ERROR_CODES = {
    "SA-SWNODE-01": "Supply a reason, valid options and hosts within the limit.",
    "SA-SWNODE-02": "Check the SolarWinds (manage nodes) credential, connection and time budget.",
    "SA-SWNODE-03": "Supply a unique node Caption or DNS name.",
    "SA-SWNODE-04": "Verify the node identity and run the job again.",
    "SA-SWNODE-05": "Check the account's node management rights and the node state.",
    "SA-SWNODE-06": "Inspect the node window in SolarWinds before retrying.",
    "SA-SWNODE-07": "Check the cluster name and VMware vCenter credential.",
}


class Manager(rs.Manager):
    VERBS = ("Unmanage", "Remanage")


def failed(host, number, detail, name=""):
    code = "SA-SWNODE-%02d" % number
    why = "%s: %s. Fix: %s" % (code, " ".join(str(detail).split()).rstrip("."), ERROR_CODES[code])
    return dict(host=host, node=name, result="failed", code=code, why=why)


def manage_one(client, host, match, action, span, check, deadline, clock, tz):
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
        start, end = rs.parse(n["from"], tz), rs.parse(n["until"], tz)        # a naive SWIS time: the site's zone
        if (n["unmanaged"] or (existing and start is not None and start <= now)) and (
                end is None or end >= rs.parse(until)):
            return dict(row, why="already unmanaged until %s - left as it is" % (n["until"] or "?"))
        args.extend([rs.stamp(now), until, False])
        detail = "until " + until
        if existing:
            detail += " (was %s)" % rs.shown_raw(n)
    else:
        if not existing:
            return dict(row, why="not unmanaged")
        detail = "node"
    if check:
        return dict(row, result="would", why="would %s %s" % (action, detail))
    try:
        client.invoke(action.capitalize(), args)
    except rs.sw.SwisError as exc:
        return failed(host, 5, exc, name)
    why = "%sd %s" % (action, detail)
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


def run(client, hosts, action, duration, check, forever_days=3650, budget=300, clock=None, tz=None):
    clock = clock or (lambda: datetime.datetime.now(rs.U))
    start = clock()
    deadline = start + datetime.timedelta(seconds=budget)
    span = (datetime.timedelta(days=forever_days) if duration == "until_remanage"
            else datetime.timedelta(hours=int(duration[:-1])))
    try:
        matches = rs.find(client, [{"host": h} for h in hosts], deadline, clock)
    except rs.sw.SwisError as exc:
        return [failed(h, 2, exc) for h in hosts]
    return [manage_one(client, h, matches[h], action, span, check, deadline, clock, tz) for h in hosts]
