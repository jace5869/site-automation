"""Finder and single-host headlines. All inputs are scoped by the caller.
Search uses the normal host_search inventory cache. Opening a sheet shares
the To fix snapshot. Container headlines use only an already read inventory.
"""

from urllib.parse import urlencode

import to_fix


def inventory_host(name, listing, site):
    groups = [g for g, members in listing.get("groups", {}).items() if name in members]
    return dict(name=name, os="Windows" if name in (listing.get("win") or ()) else "",
                site=site(name) or "", group=next(iter(groups), ""), ip=listing.get("addresses", {}).get(name, ""))


def find(query, hosts, cards, reports, tickets, problems, base, total=None):
    q = query.casefold()
    out = dict(q=query, hosts=[], jobs=[], tickets=[], reports=[], more={})
    for host in hosts[:8]:
        out["hosts"].append(dict(host, open=sum(not r["quiet"] for r in problems.get(host["name"], ()))))
    if (total or len(hosts)) > 8:
        out["more"]["hosts"] = (total or len(hosts)) - 8
    for card in cards:
        if q in card["title"].casefold() and len(out["jobs"]) < 8:
            href = base + "actions/" + card["name"]
            if card["view_only"] or card["off"]:
                href = base + "actions?" + urlencode({"q": card["title"]})
            out["jobs"].append(dict(title=card["title"], href=href, group=card["grp"]))
    for t in tickets:
        if q in (t["number"] + " " + t["title"]).casefold() and len(out["tickets"]) < 8:
            out["tickets"].append(dict(number=t["number"], title=t["title"], href=base + "insights"))
    for r in reports:
        if q in (r["name"] + " " + r["title"]).casefold() and len(out["reports"]) < 8:
            out["reports"].append(dict(title=r["title"], href=r["href"]))
    return out


def sheet(host, base, sources, actions, problems):
    name = host["name"]
    cards = []
    def card(key, label, sev, headline, href):
        cards.append(dict(key=key, label=label, sev=sev, headline=headline, href=href, open_label="Open " + label))

    seen = set()
    for report, server in sources.get("servers", ()):
        if server["host"] != name:
            continue
        key = "patching" if "patch" in report["name"].lower() else "health" if "health" in report["name"].lower() else ""
        if key and key not in seen:
            seen.add(key)
            sev = {"critical": "crit", "warning": "warn", "low": "none", "info": "none", "ok": "ok"}.get(server.get("status"), "notread")
            card(key, key.capitalize(), sev, server.get("worst") or server.get("status_label") or "Not read", report["href"])
    if "ops" in sources:
        doc = sources["ops"]
        severity, state = doc.get(name, (None, None))
        causes = [r for r in problems if r["source"]["label"] == to_fix.LABELS["ops"]]
        card("vmware", "VMware", causes[0]["sev"] if causes else severity or "none",
             causes[0]["title"] if causes else state or "No VMware reading for this host", base + "ops?" + urlencode({"q": name}))
    if "containers" in sources:
        c = sources["containers"].get(name)
        card("containers", "Containers", c["sev"] if c else "notread", c["headline"] if c else "Open Containers for a current reading",
             base + "containers?" + urlencode({"host": name}))
    if "tickets" in sources:
        linked = [x["ticket"] for x in problems if x.get("ticket")]
        if linked:                                      # most reports name no ticket: say nothing rather than "none"
            card("tickets", "Tickets", "warn", ", ".join(linked), base + "insights")
    if "jobs" in sources:
        job = next((j for j in sources["jobs"] if name in j["target"].split(",")), None)
        card("jobs", "Jobs", "warn" if job and job["status_group"] == "failed" else "none",
             job["title"] + " · " + job["status"] if job else "No recent runs", base + "jobs" + ("/%d" % job["id"] if job else ""))
    buttons = [b for x in problems for b in x["buttons"]]
    template = "Windows troubleshoot" if host["os"] == "Windows" else "Troubleshoot"
    buttons.extend(to_fix.targeted(base, actions, template, name))
    return dict(host, cards=cards, next=list({b["href"]: b for b in buttons}.values()))


def container_headlines(doc):
    return {h["name"]: dict(headline="%d containers · %s" % (len(h.get("containers") or []), h.get("health", "not read")),
                            sev={"unhealthy": "crit", "restarting": "warn", "healthy": "ok", "running": "ok",
                                 "not read": "notread"}.get(h.get("health", "not read"), "none")) for h in doc["hosts"]}


def volume_links(doc, shown, base):
    """Use only the current, UUID-checked Expand links from NetappLive.
    A volume name alone is not unique. Never pick an arbitrary LUN."""
    links = {}
    for v in (shown or {}).get("volumes", []):
        key = (v.get("c"), v.get("svm"), v.get("v"))
        links.setdefault(key, []).append(v.get("x") or [])

    def attach(row, v, allowed):
        key = (v.get("cluster"), v.get("svm"), v.get("name"))
        candidates = links.get(key, [])
        if all(key) and "expand" in allowed and len(candidates) == 1 and len(candidates[0]) == 1:
            row["expand_href"] = candidates[0][0]["href"]
        if "snapshots" in allowed and key[0] and key[2]:
            row["snapshots_href"] = base + "ops/snapshots?" + urlencode(dict(cluster=key[0], volume=key[2]))

    na = doc.get("netapp", {})
    blocked = {a["id"] for a in na.get("aggregates", []) if a.get("expand_blocked")}
    for v in na.get("volumes", []):
        allowed = set(doc.get("me", {}).get("links", []))
        if v.get("stale") or blocked.intersection(v.get("aggr_ids") or [v.get("aggr_id")]):
            allowed.discard("expand")
        attach(v, v, allowed)
    for cause in doc.get("causes", []):
        vols = cause["chain"].get("vols", [])
        if len(vols) == 1:
            attach(cause, vols[0], cause["links"])
    return doc


def expand_query(action, query, ids):
    """Resolve a VI deep link to one complete survey value, never a partial match."""
    fields = ("cluster", "svm", "volume")
    if not all(len(query.get(k, [])) == 1 and query[k][0] for k in fields):
        return None
    target = tuple(query[k][0] for k in fields)
    matches = [(k, v) for k, field in action["vars"].items() if field["kind"] == "choice"
               for v in field["values"] if ids(v) and ids(v)[:3] == target]
    if len(matches) != 1:
        return None
    key, text = matches[0]
    return {key: [text], "portal-job-type": ["check"], "portal-expand": [key]}


def schedule_data(aap):
    schedules, why = aap._paged("schedules/?page_size=200", 10)
    if why:
        raise ValueError("Schedules unavailable")
    runs, why = aap._paged("unified_jobs/?launch_type=scheduled&order_by=-created&page_size=200", 10)
    cutoff = None
    if why:
        # A busy controller can have years of history. Only infer missed
        # slots within the part we actually saw, never from a missing page.
        if not runs or "(more than 10 pages)" not in why:
            raise ValueError("Scheduled jobs unavailable")
        cutoff = to_fix.timestamp(runs[-1]["created"])
        if not cutoff:
            raise ValueError("Scheduled jobs incomplete")
    return schedules, runs, cutoff
