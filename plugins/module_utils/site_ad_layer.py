# -*- coding: utf-8 -*-
"""AD site matching and replication pairs for the AD report and portal."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime
import re

INF = 10 ** 6


def utc(text):
    """'2026-11-13T06:00:05Z' / '2026-11-13 06:00' / a datetime -> a naive UTC datetime, or None."""
    if isinstance(text, datetime.datetime):
        return text.replace(tzinfo=None)
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)(?::(\d\d))?", str(text or ""))
    return datetime.datetime(*[int(g) for g in m.groups()[:5]] + [int(m.group(6) or 0)]) if m else None


def code(x):
    return re.sub(r"[^A-Za-z0-9]", "", str(x or "")).upper()


def scale(opts):
    """The matrix's scale from the AD settings (low_hours, warn_hours, crit_hours) -> {low, warn, crit}."""
    o = opts or {}

    def pick(a, b, d):                                   # a 0 given is a 0 (no Low); not given: the AD job's default
        v = o.get(a, o.get(b))
        return float(d if v is None or v == "" else v)
    return {"low": pick("low_hours", "low", 4), "warn": pick("warn_hours", "warn", 6) or 6, "crit": pick("crit_hours", "crit", 24) or 24}


def cls(h, fail, o):
    if fail or h >= o["crit"]:
        return "critical"
    if h >= o["warn"]:
        return "warning"
    if o["low"] and h >= o["low"]:
        return "low"
    return "ok"


def match(sites, dcs_of, node_of, nm, site_map):
    """AD site -> (SolarWinds site or "", by, why). nm: {names, no_site, node_site {node id: site}}."""
    no_site = nm.get("no_site") or "Not placed"
    names = [str(n) for n in nm.get("names") or [] if n and str(n) != no_site and str(n) != "No site"]   # never "Not placed"
    by_lower = dict((n.lower(), n) for n in names)
    by_code = {}
    for n in names:
        if code(n):                                      # a name of only separators has no code
            by_code.setdefault(code(n), []).append(n)
    # 1.102.0 review: ad_site_map keys and values in any case - a value is the map's own site name when it names one
    sm = dict((str(k).strip().lower(), by_lower.get(str(v).strip().lower(), str(v).strip())) for k, v in (site_map or {}).items())
    node_site = nm.get("node_site") or {}
    out = {}
    for s in sites:
        if s.lower() in sm:
            t = sm[s.lower()]
            if names and t not in names:                 # a site the map does not have, or "Not placed" (1.102.0 review)
                out[s] = ("", "none", "ad_site_map names %s, which is not a site in SolarWinds - fix ad_site_map" % (t or '""'))
            else:
                out[s] = (t, "ad_site_map", "set in all.yml")
            continue
        dcs = dcs_of.get(s) or []
        nodes = [node_of.get(d.lower()) for d in dcs]
        placed = [node_site.get(str(n)) for n in nodes if n is not None and node_site.get(str(n))]
        placed = [p for p in placed if p != no_site]
        if placed and len(set(placed)) == 1:
            out[s] = (placed[0], "the DCs' nodes", "%d of %d DC%s %s SolarWinds node%s in %s" % (
                len(placed), len(dcs), "" if len(dcs) == 1 else "s", "is a" if len(placed) == 1 else "are", "" if len(placed) == 1 else "s", placed[0]))
            continue
        split = "; its DCs' nodes are in %d SolarWinds sites" % len(set(placed)) if len(set(placed)) > 1 else ""
        c = by_code.get(code(s)) or [] if code(s) else []
        if len(c) == 1:                                  # the site codes first (the user: "we use site codes"), then the name
            out[s] = (c[0], "code", ("the same code (%s)" % c[0] if c[0] == s else "the same code without separators (%s)" % c[0]) + split)
            continue
        if s.lower() in by_lower:
            out[s] = (by_lower[s.lower()], "name", "the same name" + split)
            continue
        out[s] = ("", "none", ("no DC of it is in SolarWinds" if not placed else "its DCs are in several SolarWinds sites")
                  + " and no name or code matches - set ad_site_map")
    return out


def pairs(links, site_of, now, o):
    """The replication links -> (between sites {(a, b): agg}, inside a site {site: {(dc, dc): agg}})."""
    between, inside = {}, {}
    for ln in links or []:
        a, b = str(ln.get("frm") or ""), str(ln.get("to") or "")
        sa, sb = site_of.get(a.lower()), site_of.get(b.lower())
        if not a or not b or sa is None or sb is None:
            continue
        ls = utc(ln.get("last_success"))
        h = (now - ls).total_seconds() / 3600.0 if ls and now is not None else INF     # no read time: as never (1.131.0)
        fail = int(ln.get("failures") or 0) > 0
        if sa != sb:
            k = tuple(sorted([sa, sb]))
            agg = between.setdefault(k, {})
        else:
            k = tuple(sorted([a, b], key=str.lower))
            agg = inside.setdefault(sa, {}).setdefault(k, {})
        if not agg:
            agg.update(h=0.0, fail=False, err="", parts=[], ls="", lf="", n=0, never=False)
        agg["n"] += 1
        agg["h"] = max(agg["h"], h)
        agg["fail"] = agg["fail"] or fail
        if fail and not agg["err"]:
            agg["err"] = str(ln.get("error") or "")
        nc = str(ln.get("nc") or "")
        if nc and nc not in agg["parts"]:
            agg["parts"].append(nc)
        lst = utc(ln.get("last_success"))                          # a database's DATETIME or text, an ISO time: one form
        lst = lst.strftime("%Y-%m-%dT%H:%M:%SZ") if lst else ""
        if not lst:
            agg["never"] = True                                      # one link never replicated: the pair's age is "never"
        if lst and (not agg["ls"] or lst < agg["ls"]):
            agg["ls"] = lst                                          # the oldest of the pair's last successes: its worst
        lf = utc(ln.get("last_failure"))
        lf = lf.strftime("%Y-%m-%dT%H:%M:%SZ") if lf else ""
        if fail and lf and lf > agg["lf"]:
            agg["lf"] = lf
    for agg in list(between.values()) + [x for v in inside.values() for x in v.values()]:
        agg["cls"] = cls(agg["h"], agg["fail"], o)
        agg["h"] = None if agg["h"] >= INF else round(agg["h"], 1)
    return between, inside


def index(dcs, dc_nodes=None):
    """The DCs -> (site_of {dc name, lower case: its AD site}, dcs_of {AD site: [dc]}, node_of {dc, lower case: SolarWinds node
    id}, dup {short names more than one DC has}). A DC name listed in two AD sites places no link (which one is meant is not known); a short name two DCs share
    (two domains' DC01) never finds a node by that short name - the replication data has no domain."""
    rows = [d for d in dcs or [] if isinstance(d, dict) and d.get("name") and d.get("site")]
    where = {}
    for d in rows:
        where.setdefault(str(d["name"]).lower(), set()).add(str(d["site"]))
    site_of = dict((k, next(iter(v))) for k, v in where.items() if len(v) == 1)
    dcs_of = {}
    for d in rows:
        lst = dcs_of.setdefault(str(d["site"]), [])
        if str(d["name"]) not in lst:
            lst.append(str(d["name"]))
    cnt = {}                                             # DC identities: a name in two AD sites is two DCs (1.102.0 review)
    for k, v in where.items():
        cnt[short(k)] = cnt.get(short(k), 0) + len(v)
    fq = {}
    for x in dc_nodes or []:
        if isinstance(x, dict) and x.get("dc"):
            fq.setdefault(short(x["dc"]), set()).add(str(x.get("fqdn") or x.get("domain") or "").lower())
    for k, v in fq.items():
        if len(v) > 1:
            cnt[k] = max(cnt.get(k, 0), len(v))
    dup = set(k for k, v in cnt.items() if v > 1)
    seen = {}
    for x in dc_nodes or []:
        k = str((x or {}).get("dc") or "").lower()
        if k:
            seen.setdefault(k, []).append(x.get("node_id"))
    node_of = dict((k, v[0]) for k, v in seen.items() if len(v) == 1 and v[0] is not None and short(k) not in dup)
    return site_of, dcs_of, node_of, dup


def short(name):
    """A node's or a DC's short name in lower case: 'dc01.corp.example.mil' -> 'dc01'."""
    return str(name or "").strip().split(".")[0].lower()
