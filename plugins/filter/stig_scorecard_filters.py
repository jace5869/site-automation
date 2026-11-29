# -*- coding: utf-8 -*-
"""The STIG compliance scorecard (1.58.0): a part of the "STIG Manager - checklist import" report
(playbooks/stigman_ckl_import.yml with stigman_ckl_import_mode "import and scorecard" or "scorecard"). Each run reads every
collection's open findings once (roles/stigman_ckl_import/library/site_stig_scorecard.py) and keeps a compact point
(stig_scorecard_point: the job's artifact stig_scorecard, and a row per collection in the report database). The change
and the trend are this run's point with the earlier runs' points - from AAP's job history and from the report database
(stig_scorecard_runs: one point per run). stig_scorecard: the scorecard's tiles, cards and tables, the website's version
with a sparkline per collection, the workbook's sheets and the lines for the job's log. stig_scorecard_join: the
scorecard first, then the checklist import's report as it is.

Only what was read. A finding is a rule open on an asset. "Since last week" compares this run with the run of 6 to 8
days ago, rule by rule: closed is the hosts a rule is open on fewer, opened the hosts it is open on more. A rule closed
on one host and opened on another in the same week counts as neither. Fewer than 2 weekly points: no trend line."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime
import fnmatch
import os
import re
from fractions import Fraction

DAY = 86400.0
HOUR = 3600.0
HALF = 12 * HOUR                # a week's window ends half a day after "N weeks ago, to the minute": a run a little late counts
SPARK_W, SPARK_H, SPARK_PAD = 110, 30, 4
CATS = (1, 2, 3)
CAT_WORD = {1: "CAT I", 2: "CAT II", 3: "CAT III"}
TIP_IDS = 10                    # a hover lists this many rule ids, then "N more"
OTHER_LIST = 10                 # 1.118.5: the email names this many of the STIGs in Other, then "and N more"
XLSX_CELL = 30000               # a workbook cell holds 32767 characters
WORST = {"critical": 4, "warning": 3, "low": 2, "ok": 1, "info": 0, "": 0}
# 1.67.0: stigman_scorecard_platforms' default (roles/stigman_ckl_import/defaults/main.yml repeats it; a test compares):
# in order, the first whose pattern matches a STIG's benchmark id wins (* and ?, any case); no match - Other. 1.118.5: the
# common DISA STIGs and SRGs placed (AD, IE, Adobe; Aria, VCF, Photon; network SRGs, EVVM; MariaDB, web/app SRGs; SAN) and
# Endpoint security last (its colour after the others'). Aria by "_Aria_" / " Aria " - "*Aria*" would take MariaDB.
PLATFORMS = [
    {"name": "Linux", "stigs": ["RHEL_*", "Oracle_Linux_*", "*Ubuntu*", "SLES_*", "*Linux*"]},
    {"name": "Windows", "stigs": ["MS_Windows_*", "Windows_*", "MS_SQL_*", "IIS_*", "MS_*", "Microsoft_*", "Active_Directory_*", "IE_*",
                                  "Adobe_Acrobat*", "*Acrobat*"]},
    {"name": "VMware", "stigs": ["VMW_*", "*vSphere*", "*ESXi*", "*vCenter*", "VMware*", "*_Aria_*", "* Aria *", "VCF*", "*Photon*"]},
    {"name": "Network", "stigs": ["Cisco_*", "Juniper_*", "Palo_Alto_*", "F5_*", "Arista_*", "*Router*", "*Switch*", "*Firewall*",
                                  "Application_Layer_Gateway_SRG", "IDPS_SRG", "Network_*", "Infoblox_*", "VPN*", "AAA_Services*",
                                  "MULTI-FUNCTION_DEVICE", "EVVM_*"]},
    {"name": "Applications", "stigs": ["Apache_*", "*Tomcat*", "*PostgreSQL*", "*Chrome*", "*Firefox*", "Mozilla_*", "*Kubernetes*",
                                       "Docker_*", "Oracle_Database_*", "*MongoDB*", "*JBoss*", "*Nginx*", "MariaDB_*", "Web_Server_SRG",
                                       "Application_Security_Development_STIG", "Central_Log_Server_SRG", "Container_Platform_SRG",
                                       "Cloud_Computing_*", "*ColdFusion*"]},
    {"name": "Storage", "stigs": ["NetApp_*", "*ONTAP*", "SAN"]},
    {"name": "Endpoint security", "stigs": ["ESS_*", "*McAfee*", "HBSS_*"]},
]
OTHER = "Other"
ANY = frozenset(["*"])            # a collection's hosts not listed (stigman_scorecard_hosts, or too slow): any host
HUES = 8                        # the categorical slots the looks define (--hu1 .. --hu8); a platform past them, and Other, grey


# ---- small helpers --------------------------------------------------------------------------------
def parse_time(v):
    """'2026-11-13T06:00:05Z' (or with an offset, or seconds since 1970) -> seconds since 1970, or None."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)) or re.match(r"^\d+(\.\d+)?$", str(v)):
        return float(v)
    s = str(v).strip().replace(" ", "T").replace("Z", "+00:00")
    s = re.sub(r"\.\d+", "", s)
    s = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", s)
    try:
        t = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


def _utc(t):
    return datetime.datetime.fromtimestamp(t, tz=datetime.timezone.utc)


def day_word(t):
    """6 Nov."""
    d = _utc(t)
    return "%d %s" % (d.day, d.strftime("%b"))


def _n(v):
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _count(n, word, many=None):
    """1 host, 2 hosts."""
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def _open(c):
    return _n(c.get("cat1")) + _n(c.get("cat2")) + _n(c.get("cat3"))


# ---- 1.70.0: the CORA risk score, STIG Manager's own method (its Collection dashboard's CORA panel) ----------------
CORA_WEIGHT = (10, 4, 1)         # CAT I, II, III
CORA_STATUS = {"Very High": "critical", "High": "critical", "Moderate": "warning", "Low": "ok", "Very Low": "ok"}
CORA_NOTE = ("CORA (STIG Manager's method): for each CAT, the share of its rules that are Open or not yet assessed, weighted "
             "CAT I 10, CAT II 4, CAT III 1 over the CATs that have rules.")
CORA_BANDS = ("Very High from 20 %, High from 10 %, Moderate above 0 %, Very Low at 0 %. "
              "Low: Moderate with no CAT I Open or unassessed and CAT II and CAT III each under 5 %.")


def cora(a, d, o):
    """The CORA risk score. a: the rules (assessments) of CAT I, II, III; d: how many are assessed (Open, Not a Finding or
    Not Applicable - Not Reviewed and Informational are not); o: how many are Open. -> {pct (weighted, 1 decimal), rating,
    cats: [% of CAT I, II, III Open or unassessed]}, or None when the counts are not there. As STIG Manager's own panel:
    a CAT's share is (rules - assessed + Open) / rules (0 when it has no rules); the weighted share is over the weights
    of the CATs that have rules; Very Low at 0 in every CAT, Low when CAT I is 0 and CAT II and III are under 5 %."""
    if not all(isinstance(x, (list, tuple)) and len(x) == 3 for x in (a, d, o)):
        return None
    # exact (fractions): a band's edge is exact - 100 rules each with 18, 29 and 4 Open is exactly 20 %, Very High. Only the
    # percentages shown are rounded.
    raw = [min(Fraction(1), Fraction(max(0, _n(x) - _n(y)) + _n(z), _n(x))) if _n(x) > 0 else Fraction(0) for x, y, z in zip(a, d, o)]
    weight = sum(w for w, x in zip(CORA_WEIGHT, a) if _n(x) > 0)
    avg = sum(w * r for w, r, x in zip(CORA_WEIGHT, raw, a) if _n(x) > 0) / weight if weight else Fraction(0)
    if not any(raw):
        rating = "Very Low"
    elif raw[0] == 0 and raw[1] < Fraction(1, 20) and raw[2] < Fraction(1, 20):
        rating = "Low"
    elif avg >= Fraction(1, 5):
        rating = "Very High"
    elif avg >= Fraction(1, 10):
        rating = "High"
    else:
        rating = "Moderate"
    return {"pct": round(float(avg) * 100, 1), "rating": rating, "cats": [round(float(r) * 100, 1) for r in raw]}


def _cora_of(c):
    """A read's or a point's collection (or platform) -> its CORA: ra / rd (a point) or cora_a / cora_d (a read) and CAT I, II,
    III open. None: no counts (an older STIG Manager, or a point before 1.70.0)."""
    if not isinstance(c, dict):
        return None
    a, d = c.get("ra", c.get("cora_a")), c.get("rd", c.get("cora_d"))
    return cora(a, d, [c.get("cat1"), c.get("cat2"), c.get("cat3")])


def _cora_sum(cols):
    """The CORA of several collections (or platforms) together - their counts added - and how many were summed. A
    collection without the counts is left out, never counted as 0."""
    a, d, o, n = [0, 0, 0], [0, 0, 0], [0, 0, 0], 0
    for c in cols:
        if _cora_of(c) is None:
            continue
        n += 1
        for i, k in enumerate(("cat1", "cat2", "cat3")):
            a[i] += _n((c.get("ra") or c.get("cora_a"))[i])
            d[i] += _n((c.get("rd") or c.get("cora_d"))[i])
            o[i] += _n(c.get(k))
    return (cora(a, d, o) if n else None), n


def _cora_text(x):
    return "%.1f" % x["pct"] if x else "-"


def _cora_tip(x, was=None, when=""):
    if not x:
        return "No CORA: this STIG Manager does not give the counts by severity (metrics assessmentsBySeverity)."
    t = "CORA %.1f %% - %s. Open or not assessed: CAT I %.1f %%, CAT II %.1f %%, CAT III %.1f %%." % (
        x["pct"], x["rating"], x["cats"][0], x["cats"][1], x["cats"][2])
    if was:
        d = round(x["pct"] - was["pct"], 1)
        t += " %s: %.1f %% (%s)." % (when or "Last week", was["pct"], "the same" if not d else "%s %.1f points" % (u"▲" if d > 0 else u"▼", abs(d)))
    return t


def _rules(c):
    """A point's collection -> {SV-number: (category, hosts open on)}."""
    out = {}
    for cat in CATS:
        d = c.get("r%d" % cat)
        for sv, n in (d.items() if isinstance(d, dict) else []):
            if _n(n):
                out[str(sv)] = (cat, _n(n) + out.get(str(sv), (cat, 0))[1])
    return out


def _short(name):
    return str(name or "").strip().lower().split(".")[0]


# ---- the platforms (1.67.0) ----------------------------------------------------------------------------------
def other_head(others):
    """1.118.5: the STIGs no platform matched, as a heading: "Other: 34 STIGs no platform matched"."""
    return "Other: %s no platform matched" % _count(len(others), "STIG")


def other_line(others, n=OTHER_LIST):
    """1.118.5: the email's line of them - the first n names, then how many more (the atlas, brief and ops
    websites open the whole list in How the scorecard counts)."""
    more = len(others) - n
    return "%s - %s%s. Give them a platform with stigman_scorecard_platforms." % (
        other_head(others), ", ".join(others[:n]), (" and %d more" % more) if more > 0 else "")


def _platforms(cfg):
    """stigman_scorecard_platforms -> [(name, [patterns, lower case])] in order; a bad entry is left out."""
    out = []
    for p in (PLATFORMS if cfg is None else cfg) or []:
        if isinstance(p, dict) and str(p.get("name") or "").strip() and str(p.get("name")).strip() != OTHER:
            pats = p.get("stigs") or []
            pats = [str(x).strip().lower() for x in ([pats] if isinstance(pats, str) else pats) if str(x).strip()]
            out.append((str(p["name"]).strip(), pats))
    return out


def stig_platform(bench, cfg=None):
    """A STIG's benchmark id -> its platform: the first of stigman_scorecard_platforms with a pattern that matches it (*
    and ?, any case), else Other."""
    b = str(bench or "").strip().lower()
    for name, pats in (cfg if isinstance(cfg, list) and cfg and isinstance(cfg[0], tuple) else _platforms(cfg)):
        if b and any(fnmatch.fnmatchcase(b, x) for x in pats):
            return name
    return OTHER


def _order(cfg):
    """The platform names in order, Other last."""
    return [n for n, x in _platforms(cfg)] + [OTHER]


def _hue(name, cfg):
    """A platform's categorical slot (1 .. HUES, by its place in stigman_scorecard_platforms - never by its rank); 0 = grey
    (Other, and a platform past the slots)."""
    names = [n for n, x in _platforms(cfg)]
    return names.index(name) + 1 if name in names and names.index(name) < HUES else 0


def _key(name, cfg):
    """A platform's key in the page (data-pf, the filter buttons): pf1, pf2 .. by its place; pf0 = Other."""
    names = [n for n, x in _platforms(cfg)]
    return "pf%d" % (names.index(name) + 1) if name in names else "pf0"


def _asset_platforms(c, pl):
    """{asset name: [platforms]} of a collection read (asset_stigs), each platform once."""
    out = {}
    for a, stigs in ((c or {}).get("asset_stigs") or {}).items():
        out[str(a)] = sorted(set(stig_platform(s, pl) for s in stigs or []))
    return out


def _rule_platform(r, assets, pl):
    """A rule's platform: its STIG's; a rule STIG Manager did not name the STIG of - its hosts' one platform, else Other."""
    if r.get("stig"):
        return stig_platform(r["stig"], pl)
    seen = set()
    for a in r.get("assets") or []:
        seen.update(assets.get(str(a)) or [])
    return seen.pop() if len(seen) == 1 else OTHER


def _plat_of(c, cfg):
    """A collection read -> {platform: {assets, cat1, cat2, cat3, rules: [SV-numbers]}} - an asset under each platform it
    has a STIG of, a finding under its own STIG's platform."""
    pl = _platforms(cfg)
    assets = _asset_platforms(c, pl)
    out = {}
    blank = lambda: {"assets": 0, "cat1": 0, "cat2": 0, "cat3": 0, "rules": []}     # noqa: E731
    for a, names in assets.items():
        for n in names:
            out.setdefault(n, blank())["assets"] += 1
    metrics = [x for x in (c or {}).get("checklists") or [] if isinstance(x, dict)]
    for x in metrics:                                   # 1.68.0: the counts from the metrics (a row per asset and STIG)
        e = out.setdefault(stig_platform(x.get("stig"), pl), blank())
        for k in CATS:
            e["cat%d" % k] += _n(x.get("cat%d" % k))
        if isinstance(x.get("cora_a"), list) and isinstance(x.get("cora_d"), list):     # 1.70.0: the platform's CORA counts
            e["ra"] = [_n(e.get("ra", [0, 0, 0])[i]) + _n(x["cora_a"][i]) for i in range(3)]
            e["rd"] = [_n(e.get("rd", [0, 0, 0])[i]) + _n(x["cora_d"][i]) for i in range(3)]
        else:
            e["no_cora"] = True
    for r in (c or {}).get("rules") or []:
        if not isinstance(r, dict) or not r.get("sv") or r.get("cat") not in CATS or not _n(r.get("count")):
            continue
        e = out.setdefault(_rule_platform(r, assets, pl), blank())
        if not metrics:
            e["cat%d" % r["cat"]] += _n(r["count"])
        if str(r["sv"]) not in e["rules"]:
            e["rules"].append(str(r["sv"]))
    for e in out.values():
        e["rules"].sort()
        if e.pop("no_cora", False):                     # one of its checklists without the counts: none (never a partial sum)
            e.pop("ra", None)
            e.pop("rd", None)
    return out


def _plat_known(c):
    """1.68.0: a collection read's counts can be told by platform - from the metrics per checklist, or from its rules (the
    findings' way, or the rules read). Not: the metrics per checklist and the rules both not read (the totals only)."""
    return bool(c.get("checklists")) or c.get("counts_from") == "findings" or c.get("rules_read") is not False


def _plat_unknown(c):
    """The line saying why a collection's counts by platform are not known."""
    return "its counts by platform not read (%s; %s)" % (c.get("checklists_note") or "host counts not read",
                                                       c.get("rules_note") or "rules not read")


def _only_read(read, cfg, keep):
    """stigman_scorecard_platform_filter: the read with only those platforms' findings, each collection's counts and assets
    (those with a STIG of them) from those; a collection with neither is left out. A collection not read stays."""
    pl = _platforms(cfg)
    cols = []
    for c in (read or {}).get("collections") or []:
        if not isinstance(c, dict):
            continue
        if c.get("error"):
            cols.append(c)
            continue
        assets = _asset_platforms(c, pl)
        if not _plat_known(c):                          # 1.68.0: never 0, never left out unless none of its assets is one
            if assets and not [a for a, n in assets.items() if set(n) & keep]:
                continue
            cols.append(dict(c, error=_plat_unknown(c)))
            continue
        rules = [r for r in c.get("rules") or [] if isinstance(r, dict) and _rule_platform(r, assets, pl) in keep]
        # 1.68.0: an asset's STIGs and the metrics' rows (a row per asset and STIG) of those platforms only
        mine = dict((a, [b for b in s or [] if stig_platform(b, pl) in keep]) for a, s in (c.get("asset_stigs") or {}).items()
                    if set(assets.get(str(a)) or []) & keep)
        metrics = [x for x in c.get("checklists") or [] if isinstance(x, dict) and stig_platform(x.get("stig"), pl) in keep]
        if not rules and not mine and not metrics:
            continue
        if c.get("checklists"):                         # the counts from the metrics (the rules may not have been read)
            n = dict((k, sum(_n(x.get("cat%d" % k)) for x in metrics)) for k in CATS)
        else:
            n = dict((k, sum(_n(r.get("count")) for r in rules if r.get("cat") == k)) for k in CATS)
        rec = dict(c, rules=rules, asset_stigs=mine, checklists=metrics, assets=len(mine), cat1=n[1], cat2=n[2], cat3=n[3])
        rec.pop("cora_a", None)
        rec.pop("cora_d", None)
        if c.get("checklists") and metrics and all(isinstance(x.get("cora_a"), list) and isinstance(x.get("cora_d"), list) for x in metrics):
            rec["cora_a"] = [sum(_n(x["cora_a"][i]) for x in metrics) for i in range(3)]       # 1.70.0: of those platforms only
            rec["cora_d"] = [sum(_n(x["cora_d"][i]) for x in metrics) for i in range(3)]
        cols.append(rec)
    return dict(read or {}, collections=cols)


def _only_point(point, keep):
    """A run's point with only those platforms (its collections' p): a collection without p (a point before 1.67.0) is
    left out - a gap in its line, not a wrong number."""
    if not isinstance(point, dict):
        return point
    cols = []
    for c in point.get("collections") or []:
        if not isinstance(c, dict) or not isinstance(c.get("p"), dict):
            continue
        mine = [v for k, v in c["p"].items() if k in keep and isinstance(v, dict)]
        if not mine:
            continue
        svs = set(sv for v in mine for sv in v.get("rules") or [])
        rec = dict(c, assets=sum(_n(v.get("assets")) for v in mine))
        if isinstance(c.get("h"), dict):                # 1.68.0: each host's counts of those platforms only
            rec["h"] = dict((h, dict((k, v) for k, v in pls.items() if k in keep)) for h, pls in c["h"].items()
                            if isinstance(pls, dict) and set(pls) & keep)
        for k in CATS:
            rec["cat%d" % k] = sum(_n(v.get("cat%d" % k)) for v in mine)
            rec["r%d" % k] = dict((sv, n) for sv, n in (c.get("r%d" % k) or {}).items() if sv in svs)
        rec.pop("ra", None)
        rec.pop("rd", None)
        if all(isinstance(v.get("ra"), list) and isinstance(v.get("rd"), list) for v in mine):      # 1.70.0: of those platforms only
            rec["ra"] = [sum(_n(v["ra"][i]) for v in mine) for i in range(3)]
            rec["rd"] = [sum(_n(v["rd"][i]) for v in mine) for i in range(3)]
        cols.append(rec)
    return dict(point, collections=cols)


def _has(p, name, keep=None):
    """A collection's p has this platform (an asset or a finding), and it is one stigman_scorecard_platform_filter shows."""
    v = (p or {}).get(name) if isinstance(p, dict) else None
    return isinstance(v, dict) and bool(_n(v.get("assets")) or v.get("rules")) and (not keep or name in keep)


def _together(since):
    """The website's "Since last week": each count kept with its word (a non-breaking space), so a narrow column wraps
    between them, never one word a line (the email and the job's lines keep plain spaces)."""
    return re.sub(r"(\d+|none) (closed|opened)", u"\\1\u00a0\\2", re.sub(u"^([▲▼▬]) ", u"\\1\u00a0", str(since)))


_DASH = []


def dash_module():
    """1.71.0: plugins/filter/report_dash_filters.py (the dashboards), by its path."""
    if not _DASH:
        import importlib.util
        spec = importlib.util.spec_from_file_location("report_dash_for_stig",
                                                      os.path.join(os.path.dirname(os.path.abspath(__file__)), "report_dash_filters.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _DASH.append(mod)
    return _DASH[0]


def _host_id(c, h):
    """A host's row in Hosts (the dashboard's link to it)."""
    return "host-%s-%s" % (_slug(c.get("id")), _slug(h))


def _split(x, cfg):
    """1.71.0: a point's collection -> [(platform key, host, category, open)] - each host's counts per platform (h), then
    what the platforms' counts (p) have more of (host ""), then what the collection's own counts have more of (platform
    ""): every total stays the collection's own number, whatever the finer counts add up to."""
    out, hostsum = [], {}
    for h, pls in sorted(((x or {}).get("h") or {}).items()):
        for name, v in sorted((pls or {}).items()) if isinstance(pls, dict) else []:
            pf = _key(name, cfg)
            for k in CATS:
                n = _n(v[k - 1]) if isinstance(v, (list, tuple)) and len(v) >= k else 0
                if n:
                    out.append((pf, str(h), k, n))
                    hostsum[(pf, k)] = hostsum.get((pf, k), 0) + n
    pr = (x or {}).get("p") if isinstance((x or {}).get("p"), dict) else {}
    pfs = {}
    for name, e in pr.items():
        if isinstance(e, dict):
            pf = _key(name, cfg)
            for k in CATS:
                pfs[(pf, k)] = pfs.get((pf, k), 0) + _n(e.get("cat%d" % k))
    for (pf, k), n in sorted(pfs.items()):
        if n - hostsum.get((pf, k), 0):
            out.append((pf, "", k, n - hostsum.get((pf, k), 0)))
    for k in CATS:
        known = sum(n for (pf, kk), n in pfs.items() if kk == k) + sum(n for (pf, kk), n in hostsum.items() if kk == k and (pf, kk) not in pfs)
        if _n((x or {}).get("cat%d" % k)) - known:
            out.append(("", "", k, _n((x or {}).get("cat%d" % k)) - known))
    return out


def _cora_split(x, cfg):
    """1.71.0: a point's collection -> [(platform key, category, rules, assessed, open)] for the CORA tile: per platform
    when every platform has its counts, the rest at platform ""; [] without the counts."""
    if _cora_of(x) is None:
        return []
    pr = x.get("p") if isinstance(x.get("p"), dict) else {}
    parts = [(name, e) for name, e in pr.items() if isinstance(e, dict)]
    whole = [_n(v) for v in x["ra"]], [_n(v) for v in x["rd"]], [_n(x.get("cat%d" % k)) for k in CATS]
    out = []
    if parts and all(isinstance(e.get("ra"), list) and isinstance(e.get("rd"), list) for n, e in parts):
        acc = {}
        for name, e in parts:
            pf = _key(name, cfg)
            for k in CATS:
                v = acc.setdefault((pf, k), [0, 0, 0])
                v[0] += _n(e["ra"][k - 1])
                v[1] += _n(e["rd"][k - 1])
                v[2] += _n(e.get("cat%d" % k))
        for (pf, k), v in sorted(acc.items()):
            out.append((pf, k, v[0], v[1], v[2]))
        for k in CATS:
            rest = [whole[j][k - 1] - sum(v[j] for (pf, kk), v in acc.items() if kk == k) for j in range(3)]
            if any(rest):
                out.append(("", k, rest[0], rest[1], rest[2]))
    else:
        out = [("", k, whole[0][k - 1], whole[1][k - 1], whole[2][k - 1]) for k in CATS]
    return out


def _dashboard(good, by_id, base, wk, now, point, cfg, names, tot, ranked, hv, pairs, fixed, scans, heads):
    """1.71.0: the scorecard's dashboard (report_dash_filters): the facts - open (collection, platform, host, CAT), was
    (the same of the run a week ago), delta (closed and opened since), trend (a week each), cora (the CORA counts) and the
    rules' and the hosts' - and the panels: the tiles, Open by collection, the weekly line, Fix these first, Worst hosts."""
    D = dash_module()
    if not good:
        return {}
    pl = _platforms(cfg)
    key = lambda c: "c%s" % c.get("id")             # noqa: E731
    o_rows, w_rows, d_rows, c_rows, cw_rows = [], [], [], [], []
    for c, was in pairs:
        x = by_id.get(str(c.get("id"))) or dict((k, c.get(k)) for k in ("cat1", "cat2", "cat3"))
        o_rows += [(key(c), pf, h, "k%d" % k, n) for pf, h, k, n in _split(x, cfg)]
        c_rows += [(key(c), pf, "k%d" % k, a, d, n) for pf, k, a, d, n in _cora_split(x, cfg)]
        if was is None:
            continue
        w_rows += [(key(c), pf, h, "k%d" % k, n) for pf, h, k, n in _split(was, cfg)]
        cw_rows += [(key(c), pf, "k%d" % k, a, d, n) for pf, k, a, d, n in _cora_split(was, cfg)]
        ch = change(was, x)
        if ch is None:
            continue
        acc = {}
        if ch["how"] == "hosts":
            plats = set(n for v in list((was.get("h") or {}).values()) + list((x.get("h") or {}).values()) if isinstance(v, dict) for n in v)
            for name in sorted(plats):
                cp = change(was, x, platform=name) or {}
                for j, part in ((0, "closed_rules"), (1, "opened_rules")):
                    for h, k, n in cp.get(part) or []:
                        acc.setdefault((_key(name, cfg), str(h), k), [0, 0])[j] += n
        for k in CATS:
            for j, part in ((0, "closed_rules"), (1, "opened_rules")):
                rest = sum(n for i, kk, n in ch[part] if kk == k) - sum(v[j] for (pf, h, kk), v in acc.items() if kk == k)
                if rest:
                    acc.setdefault(("", "", k), [0, 0])[j] += rest
        d_rows += [(key(c), pf, h, "k%d" % k, v[0], v[1]) for (pf, h, k), v in sorted(acc.items()) if v[0] or v[1]]
    t_rows = []
    for i, (t, r) in enumerate(wk):
        if r is None:
            continue
        for c in good:
            x = (by_id.get(str(c.get("id"))) or {}) if r["_t"] == now else _find(r, c)
            if not x:
                continue
            # the collection is there that week: a row each CAT, 0 or not; so is each platform it recorded (1.71.0b: a
            # platform at 0 is a measured 0, not a gap)
            seen = set([""] + [_key(name, cfg) for name, e in ((x.get("p") or {}) if isinstance(x.get("p"), dict) else {}).items()
                               if isinstance(e, dict)])
            acc = dict(((pf, k), 0) for pf in seen for k in CATS)
            for pf, h, k, n in _split(x, cfg):
                acc[(pf, k)] = acc.get((pf, k), 0) + n
            t_rows += [(i, key(c), pf, "k%d" % k, n) for (pf, k), n in sorted(acc.items()) if n or pf in seen]
    # the rules (the Findings' order, its rows) and the hosts (the Hosts' order and rows)
    rmap = dict((a["sv"], i) for i, a in enumerate(ranked))
    r_rows = []
    for c in good:
        ap = _asset_platforms(c, pl)
        for r in c.get("rules") or []:
            if not isinstance(r, dict) or r.get("sv") not in rmap or r.get("cat") not in CATS:
                continue
            pf, hs = _key(_rule_platform(r, ap, pl), cfg), [str(h) for h in r.get("assets") or []]
            r_rows += [(rmap[r["sv"]], key(c), pf, h, "k%d" % r["cat"], 1) for h in hs]
            if _n(r.get("count")) > len(hs):
                r_rows.append((rmap[r["sv"]], key(c), pf, "", "k%d" % r["cat"], _n(r.get("count")) - len(hs)))
    h_rows = []
    for i, (c, h, stigs, cats, oldest, plats, rl) in enumerate(hv[:VIEW_MAX]):
        per = ((by_id.get(str(c.get("id"))) or {}).get("h") or {}).get(h)
        if isinstance(per, dict) and per:
            for name, v in sorted(per.items()):
                h_rows += [(i, key(c), _key(name, cfg), h, "k%d" % k, _n(v[k - 1])) for k in CATS if _n(v[k - 1])]
        else:
            pf = _key(plats[0], cfg) if len(plats) == 1 else ""
            h_rows += [(i, key(c), pf, h, "k%d" % k, cats[k - 1]) for k in CATS if cats[k - 1]]
    a_rows = []                                     # the assets: each by name (once per platform), the rest without one
    for c in good:
        named = _asset_platforms(c, pl)
        for a, plats in sorted(named.items()):
            a_rows += [(key(c), _key(n, cfg), a, 0) for n in plats] or [(key(c), "", a, 0)]
        if _n(c.get("assets")) > len(named):
            a_rows.append((key(c), "", "", _n(c.get("assets")) - len(named)))
    facts = {"open": D.dash_fact(["col", "pf", "h", "cat", "n"], o_rows, ["h"]),
             "assets": D.dash_fact(["col", "pf", "h", "n"], a_rows, ["h"]),
             "trend": D.dash_fact(["w", "col", "pf", "cat", "n"], t_rows),
             "rules": D.dash_fact(["i", "col", "pf", "h", "cat", "n"], r_rows, ["h"]),
             "hosts": D.dash_fact(["i", "col", "pf", "h", "cat", "n"], h_rows, ["h"])}
    vs = day_word(base["_t"]) if base else ""
    if base:
        facts["was"] = D.dash_fact(["col", "pf", "h", "cat", "n"], w_rows, ["h"])
        facts["delta"] = D.dash_fact(["col", "pf", "h", "cat", "closed", "opened"], d_rows, ["h"])
    if c_rows:
        facts["cora"] = D.dash_fact(["col", "pf", "cat", "a", "d", "o"], c_rows)
        if cw_rows:
            facts["cora_was"] = D.dash_fact(["col", "pf", "cat", "a", "d", "o"], cw_rows)
    since = "vs %s" % vs if vs else ""
    tiles = ([{"t": "cora", "label": "CORA risk", "fact": "cora", "was": "cora_was" if cw_rows else "", "match": ["col"], "since": "since %s" % vs if vs else ""}]
             if c_rows else [])
    tiles += [{"t": "sum", "label": "CAT I open", "fact": "open", "col": "n", "where": {"cat": "k1"}, "cat": 1, "status": "any",
               "was": "was" if base else "", "since": since},
              {"t": "sum", "label": "CAT II open", "fact": "open", "col": "n", "where": {"cat": "k2"}, "cat": 2, "status": "any-warning",
               "was": "was" if base else "", "since": since},
              {"t": "sum", "label": "CAT III open", "fact": "open", "col": "n", "where": {"cat": "k3"}, "cat": 3,
               "was": "was" if base else "", "since": since}]
    if base:
        tiles.append({"t": "pair", "label": "This week", "fact": "delta", "cols": ["closed", "opened"], "words": ["closed", "opened"],
                      "since": "since %s" % vs})
    if fixed or scans:
        tiles.append({"t": "fixed", "label": "Fixed on host, still open", "value": len(fixed), "note": "Low - the next import closes them",
                      "status": "low" if fixed else "ok"})
    stacks = [["k1", "CAT I", 1], ["k2", "CAT II", 2], ["k3", "CAT III", 3]]
    rule_cols = [{"h": "Rule", "v": "label"}, {"h": "CAT", "v": "cat"}, {"h": "What it checks", "v": "text"},
                 {"h": "Hosts", "v": "n", "num": True}, {"h": "Weight", "v": "s", "num": True, "bar": True}]
    host_cols = [{"h": "Host", "v": "label"}, {"h": "I", "v": "k1", "num": True, "cat": 1}, {"h": "II", "v": "k2", "num": True, "cat": 2},
                 {"h": "III", "v": "k3", "num": True, "cat": 3}, {"h": "Weight", "v": "s", "num": True}]
    vs_word = "vs %s" % vs if vs else ""
    panels = [D.dash_meta([{"text": "Read %s UTC" % _utc(now).strftime("%a %d %b %H:%M")} if now else {},
                           {"t": "count", "fact": "assets", "word": "asset", "words": "assets", "key": ["col", "h"]},
                           {"text": vs_word} if vs_word else {}]),
              D.dash_tiles(tiles),
              D.dash_bars("Open by collection", "open", "col", stacks,
                          [{"k": key(c), "name": c["name"], "href": "#col-%s" % _slug(c.get("id"))} for c in good],
                          more={"label": "Explore", "href": "sec:By collection"}, span=5),
              D.dash_series("Open findings, %d weeks" % len(wk), "trend", heads, [r is not None for t, r in wk],
                            [{"name": "All open", "where": {}}, {"name": "CAT I", "where": {"cat": "k1"}, "cat": 1}],
                            table_href="sec:The numbers behind the lines",
                            note="one point a week", span=7),
              D.dash_top("Fix these first: top findings by weight", "rules",
                         [{"label": a["sv"], "href": "#rule-%s" % _slug(a["sv"]), "cat": a["cat"], "text": a["title"]} for a in ranked],
                         rule_cols, more={"label": "All", "href": "sec:Findings"}, span=7),
              D.dash_top("Worst hosts by weight", "hosts",
                         [{"label": h, "href": "#" + _host_id(c, h), "text": c["name"]} for c, h, stigs, cats, oldest, plats, rl in hv[:VIEW_MAX]],
                         host_cols, more={"label": "All", "href": "sec:Hosts"}, span=5)]
    return D.dash_finish({"v": 1, "weights": {"k1": 10, "k2": 4, "k3": 1}, "facts": facts, "panels": panels,
                          "notby": {"h": "Not by host: a week's point keeps no host list.",
                                    "cat": "CORA counts every CAT."}})


VIEW_MAX = 3000                 # the Findings and Hosts views: this many rows on the page (the workbook has every one)
HOSTS_MAX = 300                 # a rule opened: this many hosts
RULES_MAX = 300                 # a host opened: this many rules


def _hosts_of(c, pl):
    """1.68.0: a collection read -> {host: {stigs: {benchmark: [c1, c2, c3]}, cats: [c1, c2, c3], oldest, platforms, rules:
    [(cat, rule word, title)]}} - from STIG Manager's metrics (checklists: a row per asset and STIG) when it gave them,
    else from the rules' hosts; each host's rules when the rules were read with their hosts."""
    out = {}
    blank = lambda: {"stigs": {}, "cats": [0, 0, 0], "oldest": "", "platforms": [], "rules": []}     # noqa: E731
    for x in c.get("checklists") or []:
        if not isinstance(x, dict) or not x.get("asset"):
            continue
        e = out.setdefault(str(x["asset"]), blank())
        v = [_n(x.get("cat1")), _n(x.get("cat2")), _n(x.get("cat3"))]
        e["stigs"][str(x.get("stig") or "")] = v
        e["cats"] = [e["cats"][k] + v[k] for k in range(3)]
        if x.get("min_ts") and (not e["oldest"] or str(x["min_ts"]) < e["oldest"]):
            e["oldest"] = str(x["min_ts"])
    from_rules = not out
    for r in c.get("rules") or []:
        if not isinstance(r, dict) or r.get("cat") not in CATS:
            continue
        word = "%s (%s)" % (r.get("sv"), r.get("version")) if r.get("version") else str(r.get("sv"))
        for a in r.get("assets") or []:
            e = out.setdefault(str(a), blank())
            e["rules"].append((r["cat"], word, str(r.get("title") or "")))
            if from_rules:
                e["cats"][r["cat"] - 1] += 1
                st = e["stigs"].setdefault(str(r.get("stig") or "?"), [0, 0, 0])
                st[r["cat"] - 1] += 1
    stigs = c.get("asset_stigs") or {}
    names = [n for n, x in pl]
    for h, e in out.items():
        found = set(stig_platform(b, pl) for b in list(e["stigs"]) + list(stigs.get(h) or []) if b and b != "?")
        e["platforms"] = [n for n in names + [OTHER] if n in found]
    return out


def _why(c):
    """Why a collection's rules (or their hosts) were not read: "STIG Manager was slow: over 600s, ..." ('' when they were)."""
    hw = str(c.get("rules_note") or c.get("hosts") or "")
    if hw == "off":
        return "stigman_scorecard_hosts is false"
    m = re.match(r"^(?:rules not read|hosts not listed) \((.*)\)$", hw)
    return m.group(1) if m else ("" if hw in ("", "listed") else hw)


def _not_read(c):
    """A line: a collection's rules (or their hosts) were not read, and why."""
    return "Not read: %s." % (_why(c) or "the rules")


def _with_x(sec, details):
    """1.68.0: a table whose rows open in place - a first column for the open buttons (kind x), and each row's details."""
    out = dict(sec)
    out["columns"] = [""] + list(sec.get("columns") or [])
    out["kinds"] = ["x"] + list(sec.get("kinds") or [""] * (len(out["columns"]) - 1))
    out["rows"] = [[""] + list(r) for r in sec.get("rows") or []]
    for k in ("column_titles",):
        if sec.get(k) is not None:
            out[k] = [""] + list(sec[k])
    for k in ("cell_status", "tips"):
        if sec.get(k) is not None:
            out[k] = [[""] + list(r) for r in sec[k]]
    out["details"] = details
    if sec.get("hidden_columns"):
        out["hidden_columns"] = list(sec["hidden_columns"])
    return out


def stigman_web(api):
    """1.68.0: STIG Manager's own web page, from its API's address (check_stig_stigman_api): https://stigman.example.mil/api ->
    https://stigman.example.mil/ ('' when it is no web address). Only the plain address: STIG Manager 1.6 has no links into
    a review - its page reads any #... or ?... as the answer of a sign-in and stops with an error. A later STIG Manager with
    such links changes this function only."""
    a = str(api or "").strip().split("#")[0].split("?")[0].rstrip("/")
    if not re.match(r"https?://[^\s\"'<>]+\Z", a):
        return ""
    return (a[:-4] if a.endswith("/api") else a) + "/"


def stigman_link_tip(*path):
    """A link's tooltip: where it goes, and where to look once there."""
    return "Opens STIG Manager in a new tab. Then: %s" % " > ".join(str(p) for p in path if p)


# 1.68.1: the values a go link may carry - the site portal's /stigman/go checks the same (roles/site_portal_stack/files/
# site_portal.py STIGMAN_GO); a value that cannot pass gives no go link (the plain address instead)
GO_ID = re.compile(r"^[0-9]{1,12}\Z")                  # \Z, not $: "$" also matches before a last line end (1.68.1b)
GO_BENCH = re.compile(r"^[A-Za-z0-9_.\- ]{1,255}\Z")
GO_RULE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}\Z")


def stigman_go(portal, c, b="", a="", r=""):
    """1.68.1, stigman_link_style open: the site portal's page that opens STIG Manager at a review - collection c's review
    of STIG b, or (a: an asset id) that asset's review of it; r: the rule to select. <report_portal_url>/stigman/go?c=&b=&a=&r=.
    1.69.2: c alone (no b) opens the collection itself - its own view, as a click on it in STIG Manager's tree.
    The portal page keeps the target in the browser tab (sessionStorage) and goes to STIG Manager's plain address; the
    script nginx adds to STIG Manager's page opens the review (docs/CKL_IMPORT.md). '' when a value cannot pass."""
    try:
        from urllib.parse import urlencode
    except ImportError:                          # pragma: no cover - Python 2
        from urllib import urlencode
    base = str(portal or "").strip().rstrip("/")
    c, b, a, r = (str(x or "").strip() for x in (c, b, a, r))
    if not re.match(r"^https?://[^\s\"'<>?#]+\Z", base) or not GO_ID.match(c) or (b and not GO_BENCH.match(b)):
        return ""
    if (a and not GO_ID.match(a)) or (r and not GO_RULE.match(r)) or ((a or r) and not b):
        return ""
    return base + "/stigman/go?" + urlencode([("c", c)] + ([("b", b)] if b else []) + ([("a", a)] if a else []) + ([("r", r)] if r else []))


def _worst_stig(stigs):
    """A host's STIG with the most open findings (CAT I first): its review is where a host's link opens."""
    ok = [(b, v) for b, v in (stigs or {}).items() if b and b != "?" and isinstance(v, (list, tuple))]
    return sorted(ok, key=lambda x: (-_n(x[1][0]), -_n(x[1][1]), -_n(x[1][2]), x[0].lower()))[0][0] if ok else ""


def _texts():
    """1.73.0: plugins/filter/stig_text_filters.py, by its path (the check and fix text, and what Copy copies: one rule for
    every report that lists STIG rules)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("stig_text_filters_for_scorecard",
                                                  os.path.join(os.path.dirname(os.path.abspath(__file__)), "stig_text_filters.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_TX = _texts()


def commands_of(text):
    """1.68.0: the command lines in a rule's check or fix text, for its Copy button ('' when it has none). 1.73.0: the rule
    of every STIG report - stig_text_filters.commands_of."""
    return _TX.commands_of(text)


def _text_block(t):
    """1.68.0: a rule opened - its check text and fix text. 1.73.0: Copy copies the command lines only; a text with no
    command has no button, one muted line instead (stig_text_filters.text_block)."""
    return _TX.text_block(t)


def _day_year(v):
    """2 Oct 2025 ('-' when it is no time)."""
    t = parse_time(v)
    return "%d %s" % (_utc(t).day, _utc(t).strftime("%b %Y")) if t else "-"


def _slug(text):
    return re.sub(r"[^A-Za-z0-9_-]+", "-", str(text or "")).strip("-")[:60] or "x"


def _restrict(c, svs):
    """A point's collection with only these rules (a platform's): for the change since last week of one platform."""
    if c is None:
        return None
    out = dict(c)
    for k in CATS:
        out["r%d" % k] = dict((sv, n) for sv, n in (c.get("r%d" % k) or {}).items() if sv in svs)
    return out


# ---- the point a run keeps, and the runs ------------------------------------------------------------------
def stig_scorecard_point(read, opts=None):
    """What site_stig_scorecard read -> the point this run keeps (the artifact stig_scorecard, the report database's
    rows): {v: 2, read_at, collections: [{id, name, assets, cat1, cat2, cat3, r1: {SV-number: hosts}, r2, r3, p}]} - the
    collections that were read; one that could not be read has no point this run. 1.67.0, p: per platform (opts
    platforms: stigman_scorecard_platforms) {assets, cat1, cat2, cat3, rules: [SV-numbers]} - every platform, whatever
    stigman_scorecard_platform_filter shows."""
    cfg = (opts or {}).get("platforms") if isinstance(opts, dict) and "platforms" in opts else None
    cols = []
    for c in (read or {}).get("collections") or []:
        if not isinstance(c, dict) or c.get("error"):
            continue
        rec = {"id": str(c.get("id") or ""), "name": str(c.get("name") or ""), "assets": _n(c.get("assets")),
               "cat1": _n(c.get("cat1")), "cat2": _n(c.get("cat2")), "cat3": _n(c.get("cat3")), "r1": {}, "r2": {}, "r3": {}}
        if _cora_of(c) is not None:                     # 1.70.0: the CORA counts (CAT I, II, III): the rules, and how many assessed
            rec["ra"], rec["rd"] = [_n(x) for x in c["cora_a"]], [_n(x) for x in c["cora_d"]]
        for r in c.get("rules") or []:
            if isinstance(r, dict) and r.get("sv") and r.get("cat") in CATS and _n(r.get("count")):
                d = rec["r%d" % r["cat"]]
                d[str(r["sv"])] = d.get(str(r["sv"]), 0) + _n(r["count"])
        if _plat_known(c):                              # 1.68.0: else no p - a gap in the platform lines, not zeros
            rec["p"] = _plat_of(c, cfg)
        # 1.68.0: were the rules read (rr), and each host's open findings per platform (h) when its hosts are known - the
        # change since last week, host by host
        rec["rr"] = bool(c.get("rules_read")) if "rules_read" in c else (bool(c.get("rules")) or not _open(rec))
        if c.get("checklists") or (rec["rr"] and c.get("hosts", "listed") == "listed"):
            pl = _platforms(cfg)
            rec["h"] = {}
            for h, x in _hosts_of(c, pl).items():
                d = {}
                for b, v in x["stigs"].items():
                    name = stig_platform(b, pl) if b and b != "?" else (x["platforms"][0] if len(x["platforms"]) == 1 else OTHER)
                    d[name] = [d.get(name, [0, 0, 0])[k] + _n(v[k]) for k in range(3)]
                d = dict((k, v) for k, v in d.items() if sum(v))
                if d:
                    rec["h"][h] = d
        cols.append(rec)
    return {"v": 3, "read_at": str((read or {}).get("read_at") or ""), "collections": cols}


def stig_scorecard_runs(current, aap=None, db=None, opts=None):
    """This run's point with the earlier runs' - from AAP's job history (site_stig_scorecard_history) and from the report
    database (site_stig_scorecard_db) - as one list, oldest first: one point per run. A run both hold (the same job, or
    the same minute read) counts once: AAP's first, then the database's. Only the window's (stigman_scorecard_weeks),
    never one after this run. -> {runs: [...], counts: {aap, db, both, used}}"""
    o = opts or {}
    now = parse_time((current or {}).get("read_at")) or 0
    since = now - (max(2, _n(o.get("weeks", 8)) or 8) * 7 + 1) * DAY
    jobs, minutes, out = {}, {}, []                     # a job ID, a minute -> where its run came from
    counts = {"aap": 0, "db": 0, "both": 0}

    def take(run, src):
        t = parse_time((run or {}).get("read_at")) if isinstance(run, dict) else None
        if t is None or not isinstance(run.get("collections"), list):
            return
        job = str(run.get("job") or "")
        job = "" if job == "0" else job
        first = jobs.get(job) if job and job in jobs else minutes.get(int(t // 60))
        if t > now or t < since:
            return
        if first is not None:                           # held already: "both" is a run AAP and the database each gave
            if src == "db" and first == "aap":
                counts["both"] += 1
            return
        if src:
            counts[src] += 1
        if job:
            jobs[job] = src
        minutes[int(t // 60)] = src
        out.append(dict(run, _t=t))

    if current:
        take(dict(current, job=str((o.get("job") or "")) or current.get("job") or ""), "")
    for run in aap or []:
        take(run, "aap")
    for run in db or []:
        take(run, "db")
    out.sort(key=lambda r: r["_t"])
    return {"runs": out, "counts": dict(counts, used=len(out))}


# ---- the weeks, the change since last week ----------------------------------------------------------------
def weekly(runs, now, weeks, trim=True):
    """One point a week: the last run of each of the weeks ending now (a week's window ends half a day after "N weeks
    ago", so a run a little late still counts for its week). -> [(the week's last day, run or None)], oldest first, from
    the first week that has a run."""
    out = []
    for k in range(max(1, weeks) - 1, -1, -1):
        end = now - k * 7 * DAY + (HALF if k else 0)
        inside = [r for r in runs if now - (k + 1) * 7 * DAY + HALF < r["_t"] <= end]
        out.append((now - k * 7 * DAY, inside[-1] if inside else None))
    while trim and len(out) > 1 and out[0][1] is None:      # 1.71.0: the dashboard keeps every week (trim False)
        out.pop(0)
    return out


def baseline(runs, now):
    """The run "last week" is compared with: the one nearest 7 days before this run, 6 to 8 days ago. None: no such run."""
    near = [r for r in runs if 6 * DAY - HOUR <= now - r["_t"] <= 8 * DAY + HOUR]
    return min(near, key=lambda r: abs(now - r["_t"] - 7 * DAY)) if near else None


def _find(run, c):
    """A collection in another run's point: by its id, else by its name."""
    cols = [x for x in (run or {}).get("collections") or [] if isinstance(x, dict)]
    for x in cols:
        if str(x.get("id")) == str(c.get("id")):
            return x
    for x in cols:
        if str(x.get("name", "")).lower() == str(c.get("name", "")).lower():
            return x
    return None


def _hcat(c, platform=None):
    """1.68.0: a point's collection -> {(host, category): open findings} (of one platform, or all)."""
    out = {}
    for h, pls in ((c or {}).get("h") or {}).items():
        for pl, v in (pls or {}).items() if isinstance(pls, dict) else []:
            if platform and pl != platform:
                continue
            for k in CATS:
                n = _n(v[k - 1]) if isinstance(v, (list, tuple)) and len(v) >= k else 0
                if n:
                    out[(str(h), k)] = out.get((str(h), k), 0) + n
    return out


def comparable(before, now):
    """How two points of one collection compare (1.68.0): 'hosts' - both have each host's counts; 'rules' - both read the
    rules (points of 1.58.0 to 1.67.x always did); '' - neither (the rules were not read in one of the two runs)."""
    if before is None or now is None:
        return ""
    if isinstance(before.get("h"), dict) and isinstance(now.get("h"), dict):
        return "hosts"
    if _rules_known(before) and _rules_known(now):
        return "rules"
    return ""


def _rules_known(c):
    """A point's collection read its rules: rr (1.68.0), not nr (1.66.2's "counts only"); older points always did."""
    return bool(c.get("rr", not c.get("nr", False)))


def change(before, now, platform=None):
    """Two points of one collection -> {closed, opened, closed_rules: [(key, category, fewer)], opened_rules, how} or None
    (they cannot be compared). 1.68.0, how 'hosts': host by host and category, its open findings fewer (closed) and more
    (opened) - a rule closed and another opened on the same host in the same category count as neither. how 'rules' (the
    points of before 1.68.0): rule by rule, the hosts it is open on fewer and more. The largest first."""
    before, now = before or {}, now or {}              # a point not there: no finding (all closed, or all opened)
    how = comparable(before, now)
    if not how:
        return None
    if how == "hosts":
        a, b = _hcat(before, platform), _hcat(now, platform)
        closed, opened = [], []
        for key in set(a) | set(b):
            d = b.get(key, 0) - a.get(key, 0)
            if d < 0:
                closed.append((key[0], key[1], -d))
            elif d > 0:
                opened.append((key[0], key[1], d))
        closed.sort(key=lambda x: (-x[2], x[1], x[0]))
        opened.sort(key=lambda x: (-x[2], x[1], x[0]))
        return {"closed": sum(x[2] for x in closed), "opened": sum(x[2] for x in opened), "closed_rules": closed, "opened_rules": opened,
                "how": "hosts"}
    a, b = _rules(before or {}), _rules(now or {})
    closed, opened = [], []
    for sv in set(a) | set(b):
        was, cat = a.get(sv, (0, 0))[1], (b.get(sv) or a.get(sv))[0]
        n = b.get(sv, (0, 0))[1]
        if n < was:
            closed.append((sv, cat, was - n))
        elif n > was:
            opened.append((sv, cat, n - was))
    closed.sort(key=lambda x: (-x[2], x[1], x[0]))
    opened.sort(key=lambda x: (-x[2], x[1], x[0]))
    return {"closed": sum(x[2] for x in closed), "opened": sum(x[2] for x in opened), "closed_rules": closed, "opened_rules": opened,
            "how": "rules"}


def _ids(rules, word, how="rules"):
    """The hover's lines: 'Closed 19:', a rule and its hosts each (or 1.68.0 a host and its findings of a category), the
    first TIP_IDS and 'N more'."""
    if not rules:
        return ["%s: none" % word]
    out = ["%s %d:" % (word, sum(x[2] for x in rules))]
    if how == "hosts":
        out += ["  %s: %d %s" % (h, n, CAT_WORD[cat]) for h, cat, n in rules[:TIP_IDS]]
    else:
        out += ["  %s on %s" % (sv, _count(n, "host")) for sv, cat, n in rules[:TIP_IDS]]
    if len(rules) > TIP_IDS:
        out.append("  %d more (the workbook lists every one)" % (len(rules) - TIP_IDS))
    return out


def spark(points, heads, name):
    """[(column, open, cat1, cat2, cat3)] -> the sparkline's geometry (the atlas and brief looks draw it as an inline SVG):
    {w, h, points ('x,y x,y'), last [x, y], lines, mark, label (the values in words: aria-label and title), data_points
    (per point: x, y, label - the week - and text; the hover's data)}. x by week, so a week without a run is a gap."""
    if len(points) < 2:
        return {}
    vals = [p[1] for p in points]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        lo, hi = lo - 1.0, hi + 1.0
    inner_w, inner_h = SPARK_W - 2.0 * SPARK_PAD, SPARK_H - 2.0 * SPARK_PAD
    span = float(max(1, len(heads) - 1))
    pts, data = [], []
    for i, (col, v, a, b, c) in enumerate(points):
        x = round(SPARK_PAD + col / span * inner_w, 1)
        y = round(SPARK_PAD + (1.0 - (v - lo) / float(hi - lo)) * inner_h, 1)
        pts.append((x, y))
        text = "%d open: CAT I %d, CAT II %d, CAT III %d" % (v, a, b, c)
        if i:
            ch = v - points[i - 1][1]
            text += "; %s since the point before" % ("no change" if not ch else "%+d" % ch)
        data.append({"x": x, "y": y, "label": "Week to %s" % heads[col], "text": text})
    label = "%s, open findings: %d in the week to %s, %d now; by week: %s" % (
        name, vals[0], heads[points[0][0]], vals[-1], ", ".join(str(v) for v in vals))
    return {"w": SPARK_W, "h": SPARK_H, "points": " ".join("%s,%s" % q for q in pts), "last": list(pts[-1]), "lines": [],
            "mark": None, "label": label, "name": name, "data_points": data}


# ---- fixed on the host, still Open ---------------------------------------------------------------------
def fixed_rows(fixed, read):
    """What the STIG drift reports' newest jobs found fixed on the host and Open in STIG Manager (site_stig_scorecard_history:
    rows [host, collection, asset, SV-number, category, title, scanned]) -> those still Open now, in a collection this run
    read: by collection (its name), rule and asset (its name, or its short name)."""
    now = {}
    for c in (read or {}).get("collections") or []:
        if isinstance(c, dict) and not c.get("error"):
            # 1.67.0: a collection whose hosts were not listed - the rule still Open there is enough (ANY)
            listed = c.get("hosts", "listed") == "listed"
            now[str(c.get("name", "")).lower()] = dict((str(r.get("sv")), set(_short(a) for a in r.get("assets") or []) if listed else ANY)
                                                       for r in c.get("rules") or [] if isinstance(r, dict))
    out = []
    for row in (fixed or {}).get("rows") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        host, col, asset, sv = [str(x or "") for x in row[:4]]
        still = now.get(col.lower(), {}).get(sv)
        # a collection whose hosts were not listed: the row cannot be tied to its host - left out (stig_scorecard says so)
        if still is None or still is ANY or not ({_short(asset), _short(host)} & still):
            continue
        out.append([host, col, sv, str(row[4] or ""), " ".join(str(row[5] or "").split()), str(row[6] or "")])
    out.sort(key=lambda r: (r[1].lower(), r[0].lower(), r[2]))
    return out


# ---- the scorecard ---------------------------------------------------------------------------------------
def _portal():
    """plugins/filter/portal_filters.py, by its path (Ansible loads filter files by path: they cannot import each other)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("portal_filters_for_stig",
                                                  os.path.join(os.path.dirname(os.path.abspath(__file__)), "portal_filters.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def stig_scorecard(read, point, runs, opts=None):
    """The scorecard. read: site_stig_scorecard's result; point: stig_scorecard_point's; runs: stig_scorecard_runs' runs
    (this run's among them). opts: weeks (stigman_scorecard_weeks), top (stigman_scorecard_top), cat2_warn
    (stigman_scorecard_cat2_warn), fixed (site_stig_scorecard_history's), history (lines: where the earlier points came
    from), api (STIG Manager's address), list_max, portal (1.67.0, report_portal_url: the website's copy gets an
    Import checklists button and a Recheck link on each row fixed on the host, still Open); 1.118.5: rules_timeout, hosts_timeout, text_timeout, timeout - the
    settings' values in the hints of Slow or not read). -> {ok, error, title, status, subtitle, tiles, sections (the email's and
    the other looks'), web (the same with the sparkline column), notes (the last section: how it is counted), xlsx, lines,
    counts}"""
    o = opts or {}
    read = read or {}
    n_weeks = max(2, _n(o.get("weeks", 8)) or 8)
    top_n = max(1, _n(o.get("top", 5)) or 5)
    cat2_warn = _n(o.get("cat2_warn"))
    list_max = max(1, _n(o.get("list_max", 200)) or 200)
    host = re.sub(r"^https?://([^/:]+).*$", r"\1", str(o.get("api") or ""))
    web_url = stigman_web(o.get("api"))              # 1.68.0: the names on the page open STIG Manager
    # 1.68.1: stigman_link_style open - at the review, through the site portal's go page (report_portal_url)
    go = str(o.get("portal") or "") if str(o.get("link_style") or "plain").lower() == "open" else ""
    if not read.get("ok"):
        why = str(read.get("error") or "STIG Manager was not read")
        return {"ok": False, "error": why, "title": "STIG compliance: not read - %s" % why[:120], "status": "critical", "subtitle": "",
                "tiles": [], "sections": [{"title": "STIG compliance scorecard: not read", "status": "critical", "lines": [
                    why, "Nothing was written. The same \"STIG Manager API\" credential as the checklist import is used, read-only."]}],
                "web": [{"title": "STIG compliance scorecard: not read", "status": "critical", "lines": [why]}], "notes": None, "xlsx": [], "lines": ["STIG compliance: not read - %s" % why], "counts": {}}

    # 1.67.0: the platforms (stigman_scorecard_platforms) and stigman_scorecard_platform_filter - a run limited to some
    cfg = o.get("platforms") if "platforms" in o else None
    names = _order(cfg)
    asked = o.get("platform_filter") or []
    asked = [x.strip() for x in (asked.split(",") if isinstance(asked, str) else asked) if str(x).strip()]
    keep = set(n for n in names for x in asked if n.lower() == str(x).lower())
    not_pl = [str(x) for x in asked if str(x).lower() not in [n.lower() for n in names]]
    if keep:
        read = _only_read(read, cfg, keep)
        point = _only_point(point, keep)
        runs = [_only_point(r, keep) for r in runs or []]
    now = parse_time((point or {}).get("read_at")) or parse_time(read.get("read_at")) or 0
    runs = sorted([dict(r, _t=r.get("_t") or parse_time(r.get("read_at")) or 0) for r in runs or [] if isinstance(r, dict)],
                  key=lambda r: r["_t"])
    runs = [r for r in runs if r["_t"] <= now]
    base = baseline(runs, now)
    wk = weekly(runs, now, n_weeks)
    heads = [day_word(t) for t, r in wk]
    n_points = len([1 for t, r in wk if r is not None])
    trend = n_points >= 2
    cols = [c for c in read.get("collections") or [] if isinstance(c, dict)]
    texts = read.get("rule_texts") if isinstance(read.get("rule_texts"), dict) else {}     # 1.68.0: {sv: {rule, check, fix}}
    tinfo = read.get("texts") if isinstance(read.get("texts"), dict) else {}
    good = [c for c in cols if not c.get("error")]
    bad = [c for c in cols if c.get("error")]
    by_id = dict((str(c.get("id")), c) for c in (point or {}).get("collections") or [] if isinstance(c, dict))

    # ---- by collection
    rows, web_rows, rst, cst, sparks, tips, numbers, deltas, sheet_delta = [], [], [], [], [], [], [], [], []
    tags = []                                        # 1.67.0: each row's platforms and collection (the page's filter buttons)
    c_cora = []                                      # 1.70.0: each row's CORA and its hover (the website's and the workbook's columns)
    week_open = []                                   # the workbook's line per row: open findings each week, None a week without a run
    tot = {"cat1": 0, "cat2": 0, "cat3": 0, "assets": 0, "closed": 0, "opened": 0}
    for c in good:
        p = by_id.get(str(c.get("id"))) or {}
        for k in ("cat1", "cat2", "cat3", "assets"):
            tot[k] += _n(c.get(k))
        was = _find(base, c) if base else None
        ch = change(was, p) if was is not None else None
        c_cora.append((_cora_of(c), _cora_tip(_cora_of(c), _cora_of(was) if was is not None else None,
                                              "On %s" % day_word(base["_t"]) if base else "")))
        if ch:
            tot["closed"] += ch["closed"]
            tot["opened"] += ch["opened"]
            deltas.append((c["name"], ch))
            for word, key in (("Closed", "closed_rules"), ("Opened", "opened_rules")):
                if ch["how"] == "hosts":
                    wh, nh = _hcat(was), _hcat(p)
                    sheet_delta += [[c["name"], h, CAT_WORD[cat], word, wh.get((h, cat), 0), nh.get((h, cat), 0)] for h, cat, n in ch[key]]
                else:
                    wr, nr = _rules(was), _rules(p)
                    sheet_delta += [[c["name"], sv, CAT_WORD[cat], word, wr.get(sv, (0, 0))[1], nr.get(sv, (0, 0))[1]] for sv, cat, n in ch[key]]
        if ch is None and was is not None:
            since = "Counts only"
            tip = "%s: this run (or the one a week ago) read the counts, not the rules or the hosts - the week's change needs them." % c["name"]
        elif ch is None:
            since = "New here" if base else "-"
            tip = ("%s was not in the run of %s." % (c["name"], day_word(base["_t"]))) if base else "No run 6 to 8 days ago to compare with."
        else:
            word, icon = (("Worse", u"▲") if ch["opened"] > ch["closed"] else
                          ("Better", u"▼") if ch["closed"] > ch["opened"] else ("Same", u"▬"))
            since = u"%s %s\n%d closed, %s" % (icon, word, ch["closed"], ("%d opened" % ch["opened"]) if ch["opened"] else "none opened")
            tip = "\n".join(["%s since %s" % (c["name"], day_word(base["_t"]))] + _ids(ch["closed_rules"], "Closed", ch["how"])
                            + _ids(ch["opened_rules"], "Opened", ch["how"]))
        series = []
        for i, (t, r) in enumerate(wk):
            x = p if (r is not None and r["_t"] == now) else (_find(r, c) if r is not None else None)
            if x is not None:
                series.append((i, _open(x), _n(x.get("cat1")), _n(x.get("cat2")), _n(x.get("cat3"))))
        sp = spark(series, heads, c["name"]) if trend else {}
        at = dict((s[0], s[1]) for s in series)
        numbers.append([c["name"]] + [at.get(i, "-") for i in range(len(wk))])
        week_open.append([at.get(i) for i in range(len(wk))] if trend else [])
        worse = bool(ch and ch["opened"] > ch["closed"])
        over2 = bool(cat2_warn and _n(c.get("cat2")) >= cat2_warn)
        st = "critical" if _n(c.get("cat1")) else ("warning" if worse or over2 else "")
        st_word = "CAT I open" if st == "critical" else ("Worse" if worse else ("CAT II over %d" % cat2_warn if over2 else "OK"))
        st_tip = {"CAT I open": "CAT I open: at least one CAT I finding is open in this collection. It stays red until fixed.",
                  "Worse": "Worse: more findings opened than closed since last week.",
                  "OK": "OK: no CAT I open, and no worse than last week."}.get(
                      st_word, "%d or more CAT II findings are open (stigman_scorecard_cat2_warn)." % cat2_warn)
        head = [c["name"], _n(c.get("assets")), _n(c.get("cat1")), _n(c.get("cat2")), _n(c.get("cat3")), since]
        text = (u"%d → %d" % (series[0][1], series[-1][1])) if len(series) > 1 else "from next week"
        rows.append(head + [text, st_word])
        web_rows.append(head[:5] + [_together(head[5])] + [sp.get("label", "") if sp else "trend starts next week", st_word])
        rst.append(st)
        cst.append(["", "", "critical" if _n(c.get("cat1")) else "", "", "", "", "", ""])
        sparks.append(sp)
        tips.append(["", "", "", "", "", tip, "", st_tip])
        tags.append({"pf": " ".join(_key(n, cfg) for n in names if _has(p.get("p"), n, keep)), "col": "c%s" % c.get("id")})
    for c in bad:
        line = [c.get("name") or c.get("id"), "-", "-", "-", "-", "-", "-", "Not read"]
        rows.append(line)
        web_rows.append(list(line))
        rst.append("warning")
        cst.append([""] * 8)
        sparks.append({})
        week_open.append([])
        c_cora.append((None, ""))
        tips.append([""] * 7 + [str(c.get("error") or "")])
        tags.append({"col": "c%s" % c.get("id")})
    missing = [str(m) for m in read.get("missing") or []]
    open_col = "Open, %d weeks" % len(wk) if trend else "Open"
    columns = ["Collection", "Assets", "CAT I open", "CAT II open", "CAT III open", "Since last week", open_col, "Status"]
    titles = ["", "The assets in the collection", "Rule and asset pairs of severity high", "Severity medium", "Severity low",
              "This run against the run of 6 to 8 days ago, rule by rule",
              "Open findings (CAT I, II and III), one point a week", ""]
    notes_col = (["Not read: %s - %s" % (c.get("name") or c.get("id"), c.get("error")) for c in bad]
                 + ["%s: %s. Its counts are whole." % (c["name"], c["hosts"].replace("hosts not listed", "Hosts not listed"))
                    for c in good if str(c.get("hosts") or "").startswith("hosts not")]
                 + (["Counted from STIG Manager's metrics, the rules not read (STIG Manager was slow, stigman_scorecard_rules_timeout): %s. "
                     "Their CAT I, II and III are complete; the Findings and the rules of a host leave them out." % ", ".join(
                         str(c.get("name") or c.get("id")) for c in good if c.get("rules_read") is False)]
                    if any(c.get("rules_read") is False for c in good) else [])
                 + (["Not there, or the client cannot read it (stigman_scorecard_collections): %s." % ", ".join(missing)] if missing else [])
                 + ([] if trend else ["The trend starts next week: a line needs two weekly points, and this run is the first."])
                 + ([] if base else ["No run 6 to 8 days ago to compare with: \"Since last week\" starts with the run a week from now."]))
    sec = {"title": "By collection (%d)" % len(cols), "status": _worst_of(rst), "columns": columns, "column_titles": titles,
           "kinds": ["wrap", "num", "num", "num", "num", "wrap", "", ""], "rows": rows, "row_status": rst, "cell_status": cst,
           "tips": tips, "wrap": True, "keep_case": True}
    # 1.67.0: what was slow or not read is one short section at the end of the page, not lines under the table; the
    # trend and "no run to compare with" lines and the unknown "!" names stay in the job output only
    slow_r = [str(c.get("name") or c.get("id")) for c in good if c.get("rules_read") is False]
    slow_h = [str(c.get("name") or c.get("id")) for c in good
              if str(c.get("hosts") or "").startswith(("not listed", "hosts not")) and c.get("rules_read") is not False]
    slow_m = [str(c.get("name") or c.get("id")) for c in good if c.get("checklists_note")]
    slow_p = [str(c.get("name") or c.get("id")) for c in good if not _plat_known(c)]

    # 1.118.5: each kind says which setting helps - a timeout only when the read ran out of time
    def raise_(name, key):
        v = o.get(key)
        return "raise %s%s" % (name, " (now %s s)" % v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else "")

    def fix(cs, note, name, key):
        """One hint for a kind: raise its timeout (a read that ran out of time), the counts-only setting (not asked),
        else the job output (another error)."""
        h = []
        if any("STIG Manager was slow" in str(c.get(note) or "") for c in cs):
            h.append(raise_(name, key))
        if any(not c.get(note) for c in cs):
            h.append("stigman_scorecard_hosts is false (the counts only)")
        if any(c.get(note) and "STIG Manager was slow" not in str(c.get(note)) for c in cs):
            h.append("see the reason in the job output")
        return (" To fix: %s." % "; ".join(h)) if h else ""

    def word(cs, note, slow_word):
        """"Rules too slow" when each of them ran out of time, else "Rules not read"."""
        return slow_word if cs and all("STIG Manager was slow" in str(c.get(note) or "") for c in cs) else "not read"

    rc, hc = [c for c in good if c.get("rules_read") is False], [c for c in good if str(c.get("name") or c.get("id")) in slow_h]
    r_hint = fix(rc, "rules_note", "stigman_scorecard_rules_timeout", "rules_timeout")
    h_hint = fix(hc, "hosts", "stigman_scorecard_hosts_timeout", "hosts_timeout")
    slow_lines = (["Not read: %s - %s" % (c.get("name") or c.get("id"), c.get("error")) for c in bad]
                  + (["Rules %s, counts complete: %s.%s" % (word(rc, "rules_note", "too slow"), ", ".join(slow_r), r_hint)] if slow_r else [])
                  + (["Host lists %s, counts complete: %s.%s" % (word(hc, "hosts", "too slow"), ", ".join(slow_h), h_hint)] if slow_h else [])
                  + (["Host counts not read (STIG Manager's metrics per checklist), totals complete: %s. %s" % (", ".join(slow_m),
                      "To fix: %s." % raise_("check_stig_stigman_timeout", "timeout")
                      if all("a slow answer" in str(c.get("checklists_note")) for c in good if c.get("checklists_note"))
                      else "See the reason in the job output%s." % ("; a slow answer: " + raise_("check_stig_stigman_timeout", "timeout")
                                                                    if any("a slow answer" in str(c.get("checklists_note")) for c in good) else ""))]
                     if slow_m else [])
                  + (["Not in By platform (no host counts and no rules to tell the platforms by): %s. It follows from the reads above."
                      % ", ".join(slow_p)] if slow_p else []))
    # 1.68.0: what could not be read for the history (AAP's job history, the report database) is a not-read kind too
    hist = [str(x) for x in o.get("history") or [] if x and not str(x).startswith("Earlier points")]
    slow_lines += hist
    # 1.68.0: the rules' check and fix text - not read (no scope), or the time ran out
    asked, got = _n(tinfo.get("asked")), _n(tinfo.get("read"))
    tx = (["Check and fix text not read: %s." % str(tinfo["error"]).rstrip(".")] if tinfo.get("error") else
          ["Check and fix text too slow: %d of %d rules without it. To fix: %s." % (
              asked - got, asked, raise_("stigman_scorecard_text_timeout", "text_timeout"))]
          if tinfo.get("slow") and asked > got else [])
    slow_lines += tx
    slow_sec = ({"title": "Slow or not read (%d)" % (len(bad) + len(slow_r) + len(slow_h) + len(slow_m) + len(slow_p) + len(hist) + len(tx)),
                 "status": "warning" if bad else "info", "lines": slow_lines} if slow_lines else None)
    web_sec = dict(sec, rows=web_rows, row_tags=tags)
    if trend:
        web_sec.update(kinds=["wrap", "num", "num", "num", "num", "wrap", "spark", ""], sparks=sparks)
    if not cols:
        sec = {"title": "By collection (0)", "status": "warning",
               "lines": ["The client reads no collection%s. Give it a grant in the collections (docs/CKL_IMPORT.md)."
                         % (" of stigman_scorecard_collections" if missing else "")] + notes_col[len(bad):len(bad) + (1 if missing else 0)]}
        web_sec = dict(sec)

    # ---- the rules open on the most hosts
    allr = {}
    for c in good:
        for r in c.get("rules") or []:
            if not isinstance(r, dict) or not r.get("sv"):
                continue
            a = allr.setdefault(r["sv"], {"sv": r["sv"], "cat": r.get("cat") or 2, "version": r.get("version") or "", "title": r.get("title") or "",
                                          "hosts": 0, "where": [], "names": [], "pf": set(), "col": set(), "paths": [],
                                          "rule": str(r.get("rule") or "")})
            a["pf"].add(_key(_rule_platform(r, _asset_platforms(c, _platforms(cfg)), _platforms(cfg)), cfg))
            a["col"].add("c%s" % c.get("id"))
            a["cat"] = min(a["cat"], r.get("cat") or 2)
            a["hosts"] += _n(r.get("count"))
            a["where"].append((c["name"], _n(r.get("count"))))
            a["paths"].append((c["name"], str(r.get("stig") or ""), str(c.get("id") or ""), _n(r.get("count"))))
            a["names"] += [x for x in r.get("assets") or [] if x not in a["names"]]
    for a in allr.values():                          # 1.70.0: the weight - the hosts it is open on times its CAT's CORA weight (10, 4, 1)
        a["weight"] = a["hosts"] * CORA_WEIGHT[a["cat"] - 1]
    ranked = sorted(allr.values(), key=lambda a: (-a["weight"], -a["hosts"], a["cat"], a["sv"]))
    top = ranked[:top_n]

    def rule_word(a):
        return "%s (%s)" % (a["sv"], a["version"]) if a["version"] else a["sv"]

    def host_tip(a):
        if not a["names"]:
            return "%s is open on %s. The hosts were not listed (stigman_scorecard_hosts)." % (a["sv"], _count(a["hosts"], "host"))
        return "%s is open on %s\n%s%s\nThe workbook lists every host." % (
            a["sv"], _count(a["hosts"], "host"), ", ".join(a["names"][:12]),
            " and %d more" % (len(a["names"]) - 12) if len(a["names"]) > 12 else "")

    top_sec = {"title": "Top %d rules open across hosts" % top_n if len(ranked) > top_n else "The rules open across hosts (%d)" % len(ranked),
               "status": "critical" if any(a["cat"] == 1 for a in top) else ""}
    if top:
        top_sec.update({"text": "The rules open on the most hosts, in every collection read. Fixing one of these closes the most findings.",
                        "columns": ["Rule", "Category", "What it checks", "Hosts open", "Where"],
                        "kinds": ["wrap", "", "wrap", "num", "wrap"],
                        "rows": [[rule_word(a), CAT_WORD[a["cat"]], a["title"], a["hosts"],
                                  ", ".join("%s (%d)" % w for w in sorted(a["where"], key=lambda w: (-w[1], w[0].lower())))] for a in top],
                        "row_status": ["critical" if a["cat"] == 1 else "" for a in top],
                        "cell_status": [["", "critical" if a["cat"] == 1 else "", "", "", ""] for a in top],
                        "tips": [["", "CAT I: the most severe category. Fix these first." if a["cat"] == 1 else "", "", host_tip(a), ""] for a in top],
                        "row_tags": [{"pf": " ".join(sorted(a["pf"])), "col": " ".join(sorted(a["col"]))} for a in top],
                        "wrap": True})
        if not top_sec["status"]:
            top_sec.pop("status")
    else:
        top_sec = {"title": "The rules open across hosts (0)", "status": "ok", "lines": ["No finding is open in the collections read."]}

    # ---- fixed on the host, still Open in STIG Manager (1.56.0's level "low", with the word Low; info when there are none)
    fx = o.get("fixed") if isinstance(o.get("fixed"), dict) else {}
    fixed = fixed_rows(fx, read)
    # 1.67.0: the collections whose hosts were not listed (stigman_scorecard_hosts, or too slow) are left out of this part
    unlisted = sorted(set(str(r[1]) for r in fx.get("rows") or [] if isinstance(r, (list, tuple)) and len(r) > 1
                          for c in good if str(c.get("name", "")).lower() == str(r[1]).lower() and c.get("hosts", "listed") != "listed"),
                      key=lambda s: s.lower())
    scans = fx.get("jobs") or []
    fix_text = ("The scan says these pass; STIG Manager still has them Open. Nothing to fix on the hosts - the checklist is "
                "behind. The next checklist import (workflow 40) closes them.")
    fix_sec = {"title": "Fixed on the host, still Open in STIG Manager (%d)" % len(fixed), "status": "info"}
    if fixed:
        fix_sec.update({"status": "low", "text": fix_text, "columns": ["Host", "Collection", "Rule", "Category", "What it checks", "Scan passed", "Status"],
                        "column_titles": ["", "", "", "", "", "The day of the scan that found the rule passing", ""],
                        "kinds": ["wrap", "wrap", "", "", "wrap", "", ""],
                        "rows": [[r[0], r[1], r[2], r[3], r[4], day_word(parse_time(r[5])) if parse_time(r[5]) else r[5], "Low"]
                                 for r in fixed[:list_max]],
                        "cell_status": [["", "", "", "", "", "", "low"]] * min(len(fixed), list_max),
                        "row_status": ["low"] * min(len(fixed), list_max),
                        "tips": [["", "", "%s passes in the scan of %s; STIG Manager still has it Open." % (r[2], r[5]), "", "", "",
                                  "Low: fixed on the host, still Open in STIG Manager. Nothing to do on the host; the next "
                                  "checklist import closes it."] for r in fixed[:list_max]],
                        "row_tags": [{"pf": " ".join(sorted(allr.get(r[2], {}).get("pf") or [])),
                                      "col": " ".join("c%s" % c.get("id") for c in good if str(c.get("name", "")).lower() == r[1].lower())}
                                     for r in fixed[:list_max]],
                        "wrap": True})
        if len(fixed) > list_max:
            fix_sec["lines"] = ["%d more are in the workbook." % (len(fixed) - list_max)]
    elif scans and unlisted:
        fix_sec["lines"] = []                           # said below: the collections left out
    elif scans:
        fix_sec["lines"] = ["None: every rule the last scans (%s, %s) found passing is closed in STIG Manager too."
                            % (_count(len(scans), "job"), _count(sum(_n(j.get("assets")) for j in scans), "asset"))]
    else:
        why = "; ".join(str(w) for w in fx.get("why") or [] if w)
        fix_sec["lines"] = ["No scan results to compare with: no STIG drift report job of the last days kept its results "
                            "(stigman_scorecard_drift_templates, stigman_scorecard_drift_days)%s." % (" - " + why if why else ""),
                            "This part fills once a STIG drift report (workflow 37's check) has run on 1.58.0 or later."]

    # ---- by platform (1.67.0): each asset under each platform it has a STIG of, each finding under its STIG's platform
    pcols = [x for x in (point or {}).get("collections") or [] if isinstance(x, dict)]
    shown = [n for n in names if any(_has(x.get("p"), n, keep) for x in pcols) or n in keep]
    others = sorted(set(s for c in good for s in [r.get("stig") for r in c.get("rules") or [] if isinstance(r, dict)]
                        + [x for v in (c.get("asset_stigs") or {}).values() for x in v or []] if s and stig_platform(s, cfg) == OTHER),
                    key=lambda s: s.lower())
    based = bool(base) and any(isinstance(x.get("p"), dict) for x in (base or {}).get("collections") or [] if isinstance(x, dict))

    def psum(cols, n):
        vs = [(x.get("p") or {}).get(n) or {} for x in cols if isinstance(x, dict) and isinstance(x.get("p"), dict)]
        return dict((k, sum(_n(v.get(k)) for v in vs)) for k in ("assets", "cat1", "cat2", "cat3"))

    def pchange(n):
        out = {"closed": 0, "opened": 0, "closed_rules": [], "opened_rules": [], "how": "rules"}
        for x in pcols:
            was = _find(base, x)
            if was is None or not isinstance(was.get("p"), dict):
                continue
            if comparable(was, x) == "hosts":           # 1.68.0: host by host, the platform's findings
                ch = change(was, x, platform=n)
                out["how"] = "hosts"
            else:
                svs = set(((x.get("p") or {}).get(n) or {}).get("rules") or []) | set((was["p"].get(n) or {}).get("rules") or [])
                ch = change(_restrict(was, svs), _restrict(x, svs))
            if ch is None:
                continue
            for k in ("closed", "opened", "closed_rules", "opened_rules"):
                out[k] += ch[k]
        out["closed_rules"].sort(key=lambda r: (-r[2], r[1], r[0]))
        out["opened_rules"].sort(key=lambda r: (-r[2], r[1], r[0]))
        return out

    def pcora(n):                                    # 1.70.0: the platform's CORA - every collection's counts of it, none missing
        vs = [x["p"][n] for x in pcols if isinstance(x.get("p"), dict) and isinstance(x["p"].get(n), dict) and _has(x.get("p"), n, keep)]
        return _cora_sum(vs)[0] if vs and all(_cora_of(v) for v in vs) else None

    p_cora = []
    prow, pweb, pst, pcst, psp, ptip, ptags, ptiles, pnum, pweek, pdelta = [], [], [], [], [], [], [], [], [], [], []
    gap = False                                      # a weekly point before 1.67.0 (no platforms): the line starts later
    for n in shown:
        v = psum(pcols, n)
        opn = v["cat1"] + v["cat2"] + v["cat3"]
        ch = pchange(n) if based else None
        if ch is None:
            since = "-"
            tip = ("The run of %s has no platforms (before 1.67.0)." % day_word(base["_t"])) if base else "No run 6 to 8 days ago to compare with."
        else:
            word, icon = (("Worse", u"▲") if ch["opened"] > ch["closed"] else
                          ("Better", u"▼") if ch["closed"] > ch["opened"] else ("Same", u"▬"))
            since = u"%s %s\n%d closed, %s" % (icon, word, ch["closed"], ("%d opened" % ch["opened"]) if ch["opened"] else "none opened")
            tip = "\n".join(["%s since %s" % (n, day_word(base["_t"]))] + _ids(ch["closed_rules"], "Closed", ch["how"])
                            + _ids(ch["opened_rules"], "Opened", ch["how"]))
            pdelta.append((n, ch))
        series = []
        for i, (t, r) in enumerate(wk):
            src = point if (r is not None and r["_t"] == now) else r
            if src is None:
                continue
            if not any(isinstance(x, dict) and isinstance(x.get("p"), dict) for x in src.get("collections") or []):
                gap = True
                continue
            s = psum(src.get("collections") or [], n)
            series.append((i, s["cat1"] + s["cat2"] + s["cat3"], s["cat1"], s["cat2"], s["cat3"]))
        sp = dict(spark(series, heads, n), hue=_hue(n, cfg)) if len(series) > 1 else {}
        at = dict((s[0], s[1]) for s in series)
        pnum.append(["Platform %s" % n] + [at.get(i, "-") for i in range(len(wk))])
        pweek.append([at.get(i) for i in range(len(wk))] if len(series) > 1 else [])
        worse = bool(ch and ch["opened"] > ch["closed"])
        st = "critical" if v["cat1"] else ("warning" if worse else "")
        st_word = "CAT I open" if v["cat1"] else ("Worse" if worse else "OK")
        p_cora.append((pcora(n), _cora_tip(pcora(n))))
        head = [n, v["assets"], v["cat1"], v["cat2"], v["cat3"], since]
        prow.append(head + [(u"%d → %d" % (series[0][1], series[-1][1])) if len(series) > 1 else "from next week", st_word])
        pweb.append(head[:5] + [_together(head[5])] + [sp.get("label", "") if sp else "trend starts next week", st_word])
        pst.append(st)
        pcst.append(["", "", "critical" if v["cat1"] else "", "", "", "", "", ""])
        psp.append(sp)
        ptip.append(["", "Assets with a STIG of %s (one with STIGs of two platforms counts in each)." % n, "", "", "", tip, "",
                     {"CAT I open": "CAT I open: at least one CAT I finding of %s is open." % n,
                      "Worse": "Worse: more findings opened than closed since last week."}.get(st_word, "OK: no CAT I open, and no worse than last week.")])
        ptags.append({"pf": _key(n, cfg), "col": " ".join("c%s" % x.get("id") for x in pcols if _has(x.get("p"), n, keep))})
        ptiles.append({"label": n, "value": opn, "hue": _hue(n, cfg), "note": "%d CAT I, %s" % (v["cat1"], _count(v["assets"], "asset")),
                       "tip": "%s: %d open (CAT I %d, CAT II %d, CAT III %d) on %s." % (n, opn, v["cat1"], v["cat2"], v["cat3"], _count(v["assets"], "asset"))})
    p_trend = any(psp)
    p_cols = ["Platform", "Assets", "CAT I open", "CAT II open", "CAT III open", "Since last week", open_col, "Status"]
    p_lines = ([] if not gap or not p_trend else ["The platform lines start with 1.67.0: the earlier weeks' points have no platforms."])
    if gap and not p_trend:
        p_lines = ["The platform trend starts with this run: the earlier points have no platforms (before 1.67.0)."]
    if not_pl:
        p_lines.append("Not a platform (stigman_scorecard_platform_filter): %s. Platforms: %s." % (", ".join(not_pl), ", ".join(names)))
    if keep:
        p_lines.append("Only %s (stigman_scorecard_platform_filter). Every number on this page is of %s." % (
            ", ".join(n for n in names if n in keep), "that platform" if len(keep) == 1 else "those platforms"))
    pl_sec = {"title": "By platform (%d)" % len(shown), "status": _worst_of(pst), "columns": p_cols,
              "column_titles": ["", "Assets with a STIG of the platform", titles[2], titles[3], titles[4], titles[5], titles[6], ""],
              "kinds": ["wrap", "num", "num", "num", "num", "wrap", "", ""], "rows": prow, "row_status": pst, "cell_status": pcst,
              "tips": ptip, "wrap": True, "keep_case": True}
    job_only = list(p_lines)                   # 1.68.0: the job output only - no lines under the page's tables
    pl_web = dict(pl_sec, rows=pweb, row_tags=ptags, tiles=ptiles)
    if p_trend:
        pl_web.update(kinds=["wrap", "num", "num", "num", "num", "wrap", "spark", ""], sparks=psp)
    if not shown:
        pl_sec = {"title": "By platform (0)", "status": "info", "lines": ["No asset with a STIG, and no open finding."]}
        pl_web = dict(pl_sec)

    # ---- 1.68.0: the hosts - from STIG Manager's metrics (a row per asset and STIG), else from the rules' hosts
    pl_cfg = _platforms(cfg)
    hostrows = []                        # [(collection, host, {stig: [c1, c2, c3]}, [c1, c2, c3], oldest, platforms, [rules])]
    for c in good:
        hs = _hosts_of(c, pl_cfg)
        for h in sorted(hs):
            x = hs[h]
            hostrows.append((c, h, x["stigs"], x["cats"], x["oldest"], x["platforms"], x["rules"]))
    rule_known = dict((str(c.get("id")), c.get("hosts", "listed") == "listed" and bool(c.get("rules"))) for c in good)

    # ---- each collection's row opens: its top open rules and its worst hosts (the website)
    cdet = []
    for i, c in enumerate(good):
        mine = [r for r in c.get("rules") or [] if isinstance(r, dict)][:top_n]
        worst = sorted([x for x in hostrows if x[0] is c], key=lambda x: (-x[3][0], -x[3][1], -x[3][2], x[1].lower()))[:top_n]
        d = []
        if mine:
            d.append({"text": "Its top open rules", "columns": ["Rule", "Category", "What it checks", "Hosts open"],
                      "kinds": ["wrap", "", "wrap", "num"],
                      "rows": [[rule_word(r), CAT_WORD[r["cat"]], r.get("title") or "", _n(r.get("count"))] for r in mine]})
        elif _open(c):
            d.append({"text": _not_read(c)})
        if worst:
            d.append({"text": "Its worst hosts", "columns": ["Host", "CAT I", "CAT II", "CAT III", "Open"],
                      "kinds": ["wrap", "cat1", "cat2", "cat3", "num"], "rows": [[x[1], x[3][0], x[3][1], x[3][2], sum(x[3])] for x in worst]})
        cdet.append(d or None)
    if isinstance(web_sec.get("rows"), list) and good:
        web_sec = _with_x(web_sec, cdet + [None] * (len(web_sec["rows"]) - len(cdet)))
        web_sec["kinds"] = web_sec["kinds"][:3] + ["cat1", "cat2", "cat3"] + web_sec["kinds"][6:]
        web_sec["row_tags"] = [dict(t, id="col-%s" % _slug(c.get("id"))) for t, c in zip(web_sec["row_tags"], good)] + web_sec["row_tags"][len(good):]
        web_sec["text"] = "Open a collection for its top open rules and its worst hosts."
        if web_url:                                 # 1.68.0: a collection's name opens STIG Manager
            web_sec["cell_links"] = {"column": 1, "urls": [web_url] * len(good) + [""] * (len(web_sec["rows"]) - len(good)), "title": "",
                                     "titles": [stigman_link_tip(c["name"]) for c in good]}
        if go:                                      # 1.69.2: the name opens the collection itself (go?c=)
            cl = web_sec.setdefault("cell_links", {"column": 1, "urls": [""] * len(web_sec["rows"]), "title": "",
                                                   "titles": [""] * len(web_sec["rows"])})
            for i, c in enumerate(good):
                u = stigman_go(go, c.get("id"))
                if u:
                    cl["urls"][i] = u
                    cl["titles"][i] = "Opens the collection %s in STIG Manager (a new tab)" % c["name"]
    if isinstance(pl_web.get("rows"), list) and pl_web.get("rows"):
        pl_web = dict(pl_web, kinds=pl_web["kinds"][:2] + ["cat1", "cat2", "cat3"] + pl_web["kinds"][5:])

    # ---- 1.70.0: the CORA risk score - two columns (CORA %, Risk) on the website's tables; the email keeps its columns
    def with_cora(sec, vals):
        if not isinstance(sec.get("rows"), list) or "Since last week" not in (sec.get("columns") or []) or len(vals) != len(sec["rows"]):
            return sec
        if not any(x for x, t in vals):
            return sec                                   # no counts at all (an older STIG Manager): no columns
        at = sec["columns"].index("Since last week")

        def put(lst, add):
            return list(lst[:at]) + add + list(lst[at:])
        cs = [[""] * 2 if x is None else ["", CORA_STATUS.get(x["rating"], "")] for x, t in vals]
        return dict(sec, columns=put(sec["columns"], ["CORA %", "Risk"]),
                    column_titles=put(sec.get("column_titles") or [""] * len(sec["columns"]),
                                      ["The CORA risk score, weighted over the CATs (STIG Manager's method)", "Very Low, Low, Moderate, High or Very High"]),
                    kinds=put(sec["kinds"], ["num", ""]),
                    rows=[put(r, [_cora_text(x), x["rating"] if x else "-"]) for r, (x, t) in zip(sec["rows"], vals)],
                    cell_status=[put(r, c) for r, c in zip(sec.get("cell_status") or [[""] * len(sec["columns"])] * len(vals), cs)],
                    tips=[put(r, ["", t]) for r, (x, t) in zip(sec.get("tips") or [[""] * len(sec["columns"])] * len(vals), vals)])
    web_sec = with_cora(web_sec, c_cora)
    pl_web = with_cora(pl_web, p_cora)

    # ---- the Findings view: each open rule, opened to the hosts it is open on
    hosts_of_rule, rule_in = {}, {}                 # rule_in: (sv, collection) -> its STIG and full rule id there
    for c in good:
        for r in c.get("rules") or []:
            if isinstance(r, dict) and r.get("sv"):
                hosts_of_rule.setdefault(r["sv"], []).extend((h, c["name"]) for h in r.get("assets") or [])
                rule_in.setdefault((r["sv"], c["name"]), (r.get("stig") or "", r.get("rule") or ""))
    f_rows, f_det, f_tags, f_st = [], [], [], []
    by_name = dict((c["name"], c) for c in good)
    for a in ranked[:VIEW_MAX]:                       # the most hosts first (1.68.0: what Top rules was)
        hl = sorted(set(hosts_of_rule.get(a["sv"]) or []), key=lambda x: (x[1].lower(), x[0].lower()))
        plat = ", ".join(sorted(set(n for n in names if _key(n, cfg) in a["pf"])))
        f_rows.append(["", rule_word(a), CAT_WORD[a["cat"]], a["title"], plat, a["hosts"], a["weight"],
                       ", ".join("%s (%d)" % w for w in sorted(a["where"], key=lambda w: (-w[1], w[0].lower())))])
        hd = ({"columns": ["Host", "Collection"], "kinds": ["wrap", "wrap"], "rows": [list(x) for x in hl[:HOSTS_MAX]],
               "more": ("%d more hosts: the workbook lists every one." % (len(hl) - HOSTS_MAX)) if len(hl) > HOSTS_MAX else ""}
              if hl else {"text": "The hosts of this rule were not listed (stigman_scorecard_hosts)."})
        if go and hl:                                 # 1.68.1: a host's name opens its review, at this rule
            stig = next((pth[1] for pth in a["paths"] if pth[1]), "")
            ids = [((by_name.get(cn) or {}).get("asset_ids") or {}).get(h) for h, cn in hl[:HOSTS_MAX]]
            urls = [stigman_go(go, (by_name.get(cn) or {}).get("id"), rule_in.get((a["sv"], cn), ("", ""))[0] or stig, aid,
                               rule_in.get((a["sv"], cn), ("", ""))[1] or a["rule"]) if aid else ""
                    for (h, cn), aid in zip(hl[:HOSTS_MAX], ids)]
            if any(urls):
                hd["links"] = urls
                hd["link_titles"] = ["Opens %s's review in STIG Manager (a new tab), at %s" % (h, a["sv"]) if u else ""
                                     for (h, cn), u in zip(hl[:HOSTS_MAX], urls)]
            curls = [stigman_go(go, (by_name.get(cn) or {}).get("id")) for h, cn in hl[:HOSTS_MAX]]
            if any(curls):                            # 1.69.2: the host's Collection opens the collection itself
                hd["links2"], hd["link2_col"] = curls, 1
                hd["link2_titles"] = ["Opens the collection %s in STIG Manager (a new tab)" % cn if u else ""
                                      for (h, cn), u in zip(hl[:HOSTS_MAX], curls)]
        tb = _text_block(texts.get(a["sv"]))          # 1.68.0: its check and fix text first, then its hosts
        f_det.append([tb, hd] if tb else hd)
        f_tags.append({"pf": " ".join(sorted(a["pf"])), "col": " ".join(sorted(a["col"])), "cat": "k%d" % a["cat"],
                       "h": " ".join(sorted(set(x[0] for x in hl))), "id": "rule-%s" % _slug(a["sv"])})      # 1.71.0: the dashboard's link
        f_st.append("")
    find_sec = {"title": "Findings (%d)" % len(f_rows), "cat_cells": True,
                "columns": ["", "Rule", "Category", "What it checks", "Platform", "Hosts open", "Weight", "Where"],
                "column_titles": ["", "", "", "", "", "The hosts the rule is open on",
                                  "Hosts open times 10 (CAT I), 4 (CAT II) or 1 (CAT III): the biggest weights first",
                                  "The collections, with the hosts in each"],
                "kinds": ["x", "wrap", "", "wrap", "wrap", "num", "num", "wrap"], "rows": f_rows, "details": f_det, "row_tags": f_tags,
                "wrap": True, "keep_case": True, "hidden_columns": ["Where"],
                "text": "Biggest weight first (hosts open x 10, 4 or 1). Open a rule for the hosts it is open on."}
    if texts:
        find_sec["text"] = "Biggest weight first (hosts open x 10, 4 or 1). Open a rule for its check text, fix text and hosts."
    if web_url and f_rows:                          # 1.68.0: a rule's name opens STIG Manager; its button copies the rule's id
        shown_r = ranked[:VIEW_MAX]
        find_sec["cell_links"] = {"column": 1, "urls": [web_url] * len(f_rows), "title": "",
                                  "titles": [stigman_link_tip(" or ".join(sorted(set(p[0] for p in a["paths"]), key=lambda x: x.lower())),
                                                              next((p[1] for p in a["paths"] if p[1]), ""), a["sv"]) for a in shown_r],
                                  "copies": [a["sv"] for a in shown_r]}
    if go and f_rows:                                 # 1.68.1: the collection's review of the rule's STIG, at the rule
        cl = find_sec.setdefault("cell_links", {"column": 1, "urls": [""] * len(f_rows), "title": "", "titles": [""] * len(f_rows),
                                                "copies": [a["sv"] for a in ranked[:VIEW_MAX]]})
        for i, a in enumerate(ranked[:VIEW_MAX]):
            best = sorted([pth for pth in a["paths"] if pth[1]], key=lambda pth: (-pth[3], pth[0].lower()))
            u = stigman_go(go, best[0][2], best[0][1], "", a["rule"]) if best else ""
            if u:
                cl["urls"][i] = u
                cl["titles"][i] = "Opens %s in STIG Manager (a new tab): %s's review of %s, at the rule" % (a["sv"], best[0][0], best[0][1])
    if len(ranked) > VIEW_MAX:
        job_only.append("Findings: %d more rules than the page shows; the workbook lists every one." % (len(ranked) - VIEW_MAX))
    no_rules = [c["name"] for c in good if _open(c) and not rule_known.get(str(c.get("id")))]
    if no_rules:                                    # on the page: "Slow or not read" says it (1.67.0)
        job_only.append("Findings: the rules of %s were not read (%s)." % (", ".join(no_rules), "STIG Manager was slow or stigman_scorecard_hosts is false"))
    if not f_rows:
        find_sec = {"title": "Findings (0)", "status": "info", "lines": ["No open rule was read."] + find_sec.get("lines", [])}

    # ---- the Hosts view: each asset, opened to its open rules (or its counts per STIG when the rules were not read)
    hv = sorted(hostrows, key=lambda x: (-x[3][0], -x[3][1], -x[3][2], x[1].lower(), x[0]["name"].lower()))
    h_rows, h_det, h_tags = [], [], []
    for c, h, stigs, cats, oldest, plats, rl in hv[:VIEW_MAX]:
        h_rows.append(["", h, c["name"], ", ".join(plats) or "-", cats[0], cats[1], cats[2], sum(cats), _day_year(oldest)])
        if rl:
            h_det.append({"columns": ["Rule", "Category", "What it checks"], "kinds": ["wrap", "", "wrap"],
                          "rows": [[w, CAT_WORD[k], t] for k, w, t in sorted(rl)[:RULES_MAX]],
                          "more": ("%d more rules: the workbook lists every one." % (len(rl) - RULES_MAX)) if len(rl) > RULES_MAX else ""})
        elif stigs:
            h_det.append({"text": "Its open findings per STIG.%s" % ("" if rule_known.get(str(c.get("id"))) else " Its rules were not read (%s)." % (_why(c) or "not asked")),
                          "columns": ["STIG", "CAT I", "CAT II", "CAT III"], "kinds": ["wrap", "cat1", "cat2", "cat3"],
                          "rows": [[b] + list(v) for b, v in sorted(stigs.items())]})
        else:
            h_det.append(None)
        h_tags.append({"pf": " ".join(_key(n, cfg) for n in plats), "col": "c%s" % c.get("id"),
                       "cat": " ".join("k%d" % (k + 1) for k in range(3) if cats[k]), "h": h, "id": _host_id(c, h)})
    hosts_sec = {"title": "Hosts (%d)" % len(h_rows),
                 "columns": ["", "Host", "Collection", "Platform", "CAT I", "CAT II", "CAT III", "Open", "Oldest review"],
                 "column_titles": ["", "", "", "", "", "", "", "Open findings on the host", "Its oldest review in STIG Manager"],
                 "kinds": ["x", "wrap", "wrap", "wrap", "cat1", "cat2", "cat3", "num", "nw"], "rows": h_rows, "details": h_det,
                 "row_tags": h_tags, "wrap": True, "keep_case": True,
                 "text": "Open a host for its open rules."}
    if web_url and h_rows:                          # 1.68.0: a host's name opens STIG Manager
        hosts_sec["cell_links"] = {"column": 1, "urls": [web_url] * len(h_rows), "title": "",
                                   "titles": [stigman_link_tip(c["name"], h) for c, h, stigs, cats, oldest, plats, rl in hv[:VIEW_MAX]]}
    if go and h_rows:                                 # 1.68.1: the host's review of its STIG with the most open findings
        cl = hosts_sec.setdefault("cell_links", {"column": 1, "urls": [""] * len(h_rows), "title": "", "titles": [""] * len(h_rows)})
        for i, (c, h, stigs, cats, oldest, plats, rl) in enumerate(hv[:VIEW_MAX]):
            b, aid = _worst_stig(stigs), (c.get("asset_ids") or {}).get(h)
            u = stigman_go(go, c.get("id"), b, aid, "") if aid else ""         # no id: the plain link stays
            if u:
                cl["urls"][i] = u
                cl["titles"][i] = "Opens %s's review of %s in STIG Manager (a new tab)" % (h, b)
        cu = [stigman_go(go, c.get("id")) for c, h, stigs, cats, oldest, plats, rl in hv[:VIEW_MAX]]
        if any(cu):                                   # 1.69.2: the Collection column opens the collection itself
            hosts_sec["cell_links2"] = {"column": 2, "urls": cu, "title": "",
                                        "titles": ["Opens the collection %s in STIG Manager (a new tab)" % c["name"] if u else ""
                                                   for (c, h, stigs, cats, oldest, plats, rl), u in zip(hv[:VIEW_MAX], cu)]}
    if len(hv) > VIEW_MAX:
        job_only.append("Hosts: %d more hosts than the page shows; the workbook lists every one." % (len(hv) - VIEW_MAX))
    if not h_rows:
        hosts_sec = {"title": "Hosts (0)", "status": "info", "lines": ["No asset was read."]}

    if unlisted:                                    # the job output (no lines under the page's tables)
        job_only.append("Fixed on the host: left out %s - %s hosts were not listed, so a scan's row cannot be tied to its host." % (
            ", ".join(unlisted), "its" if len(unlisted) == 1 else "their"))
    # ---- the tiles and the cards
    c1 = tot["cat1"]
    with1 = sorted([c for c in good if _n(c.get("cat1"))], key=lambda c: (-_n(c["cat1"]), c["name"].lower()))
    since_word = "since %s" % day_word(base["_t"]) if base else ""
    # 1.70.0: the CORA risk, all collections' counts together; the week's change over the collections both runs have counts of
    cora_all, cora_n = _cora_sum(good)
    cora_note = ""
    if cora_all and base:
        pairs = [(c, _find(base, c)) for c in good]
        pairs = [(c, w) for c, w in pairs if w is not None and _cora_of(c) and _cora_of(w)]
        if pairs:
            nowc, wasc = _cora_sum([c for c, w in pairs])[0], _cora_sum([w for c, w in pairs])[0]
            dd = round(nowc["pct"] - wasc["pct"], 1)
            cora_note = ("same as %s" % day_word(base["_t"])) if not dd else (u"%s %.1f points since %s" % (u"▲" if dd > 0 else u"▼", abs(dd), day_word(base["_t"])))
    cora_tile = ([{"label": "CORA risk", "value": "%s %.1f%%" % (cora_all["rating"], cora_all["pct"]), "status": CORA_STATUS[cora_all["rating"]],
                   "note": cora_note,
                   "tip": _cora_tip(cora_all) + (" Of %s with the counts." % _count(cora_n, "collection") if cora_n < len(good) else "")}]
                 if cora_all else [])
    tiles = cora_tile + [
        {"label": "CAT I open", "cat": 1, "value": c1, "status": "critical" if c1 else "ok",
         "tip": ("CAT I: the most severe category. %s." % ", ".join("%d on %s" % (_n(c["cat1"]), c["name"]) for c in with1[:4]))
         if c1 else "CAT I: the most severe category. None open."},
        {"label": "CAT II open", "cat": 2, "value": tot["cat2"], "status": "warning" if tot["cat2"] else "ok",
         "tip": "CAT II: medium severity. %d open across %s." % (tot["cat2"], _count(len(good), "collection"))},
        {"label": "CAT III open", "cat": 3, "value": tot["cat3"],
         "tip": "CAT III: low severity. %d open across %s." % (tot["cat3"], _count(len(good), "collection"))},
        {"label": "Closed this week", "value": tot["closed"] if base else "-", "status": "ok" if base and tot["closed"] else "",
         "note": since_word or "no run last week",
         "tip": ("Hosts a rule was Open on on %s and is not now." % day_word(base["_t"])) if base else "No run 6 to 8 days ago to compare with."},
        {"label": "Opened this week", "value": tot["opened"] if base else "-",
         "status": "warning" if base and tot["opened"] > tot["closed"] else "", "note": since_word or "no run last week",
         "tip": ("Hosts a rule was not Open on on %s and is now." % day_word(base["_t"])) if base else "No run 6 to 8 days ago to compare with."},
        {"label": "Fixed on host, still open", "value": len(fixed) if (fixed or scans) else "-", "status": "low" if fixed else ("ok" if scans else ""), "note": "Low",
         "tip": "Low: fixed on the host, still Open in STIG Manager. Nothing to do on the host; the next checklist import closes it."}]
    for t in tiles:
        if not t.get("status"):
            t.pop("status", None)
        if not t.get("note") and t.get("note") is not None:
            t.pop("note")
    if not (fixed or scans):                    # 1.68.0: no drift scans - no tile either (as its section, 1.67.0)
        tiles = [t for t in tiles if t["label"] != "Fixed on host, still open"]


    # ---- the numbers behind the lines
    num_sec = None
    if trend:
        num_sec = {"title": "The numbers behind the lines (open findings per week)",
                   "text": "One point a week, a dash for a week without a run.",
                   "columns": ["Collection"] + heads, "kinds": ["wrap"] + ["num"] * len(heads),
                   "rows": numbers + (pnum if p_trend else []), "wrap": True}

    status = "critical" if c1 else ("warning" if "warning" in rst else "ok")
    # 1.68.0: one clean sentence - CAT I open, on how many collections, against last week's run
    title = "STIG compliance: %d CAT I open on %s" % (c1, _count(len(with1), "collection")) if c1 else \
        "STIG compliance: no CAT I open on %s" % _count(len(good), "collection")
    if not good:
        title = "STIG compliance: no collection read"
    elif base:
        was1 = sum(_n((_find(base, c) or {}).get("cat1")) for c in good if _find(base, c) is not None)
        d1 = c1 - was1
        title += ", %s" % ("the same as last week" if not d1 else "%d %s than last week" % (abs(d1), "fewer" if d1 < 0 else "more"))

    # ---- 1.68.0: at a glance - the worst collections (CAT I, then CAT II per asset) and the best, a line each
    def per_asset(c):
        return _n(c.get("cat2")) / float(max(1, _n(c.get("assets"))))
    order_w = sorted(good, key=lambda c: (-_n(c.get("cat1")), -per_asset(c), c["name"].lower()))
    worst_c = [c for c in order_w if _open(c)][:3]
    best_c = [c for c in sorted(good, key=lambda c: (_n(c.get("cat1")), per_asset(c), c["name"].lower())) if c not in worst_c and _n(c.get("assets"))][:2]

    def glance_line(c):
        return "%d CAT I, %d CAT II, %d CAT III on %s (%.1f CAT II per asset)" % (
            _n(c.get("cat1")), _n(c.get("cat2")), _n(c.get("cat3")),
            _count(_n(c.get("assets")), "asset"), per_asset(c))
    glance = ([{"label": "Worst", "name": c["name"], "href": "#col-%s" % _slug(c.get("id")), "text": glance_line(c),
                "status": "critical" if _n(c.get("cat1")) else "warning"} for c in worst_c]
              + [{"label": "Best", "name": c["name"], "href": "#col-%s" % _slug(c.get("id")), "text": glance_line(c), "status": "ok"}
                 for c in best_c])
    if base:
        glance.append({"label": "This week", "name": "%d closed, %d opened" % (tot["closed"], tot["opened"]), "href": "",
                       "text": "since %s" % day_word(base["_t"]), "status": "ok" if tot["closed"] >= tot["opened"] else "warning"})
    elif good:
        job_only.append("No run last week to compare with: the week's change starts with the run a week from now.")
    glance_sec = {"title": "At a glance", "status": "critical" if c1 else "ok", "glance": glance,
                  "lines": ["%s: %s - %s" % (g["label"], g["name"], g["text"]) for g in glance]}
    only = ("; only %s (stigman_scorecard_platform_filter)" % ", ".join(n for n in names if n in keep)) if keep else ""
    subtitle = "Read %s UTC%s; %s, %s%s" % (
        _utc(now).strftime("%Y-%m-%d %H:%M"), " from STIG Manager at %s" % host if host else "", _count(len(good), "collection"),
        _count(tot["assets"], "asset"), "; compared with %s" % day_word(base["_t"]) if base else "") + only
    # 1.68.0: short, and on the website only (collapsed); the long history lines are in the job output
    notes = {"title": "How the scorecard counts", "role": "notes", "collapsed": True, "lines": [
        "A finding is a rule Open on an asset, as STIG Manager has it. Nothing is written to STIG Manager.",
        "Since last week: each host's findings of a category against the run of 6 to 8 days ago. Fewer is closed, more is opened.",
        "An asset counts under each platform it has a STIG of. A finding counts under its own STIG's platform (stigman_scorecard_platforms)."]
        + ([CORA_NOTE, CORA_BANDS] if cora_all else [])
        + (["Compared with the run of %s UTC." % _utc(base["_t"]).strftime("%Y-%m-%d %H:%M")] if base else [])}
    if others:                  # 1.118.5: the names folded (a long list at a big site), opened with a click - no script
        notes["line_folds"] = [{"text": other_head(others), "more": ", ".join(others) + "."}]
        # the email (and its PDF): one short line under By platform, the first names and how many more
        pl_sec = dict(pl_sec, lines=list(pl_sec.get("lines") or []) + [other_line(others)])

    last = [slow_sec] if slow_sec else []
    fixes = [fix_sec] if (scans or fixed) else []          # 1.67.0: no scans - no section (said in the job output)
    # 1.68.0: the email - no Top rules (the Findings' order), no numbers table (the workbook's Open per week)
    sections = [glance_sec, pl_sec, sec] + fixes + last
    web = [glance_sec, pl_web, web_sec, find_sec, hosts_sec] + fixes + ([num_sec] if num_sec else []) + last
    if o.get("portal"):                       # 1.67.0, report_portal_url: the website's copy gets the site portal's links
        pf = _portal()
        web_sec = pf.add_section_link(dict(web_sec), "Import checklists", pf.portal_link(o["portal"], "ckl_import", {}))
        web_fix = dict(fix_sec)
        if fixed and fix_sec.get("rows"):
            pf.add_link_column(web_fix, [pf.portal_link(o["portal"], "stig_recheck", {"target": r[0]}) for r in fixed[:list_max]],
                               "Recheck")
        web = [glance_sec, pl_web, web_sec, find_sec, hosts_sec] + ([web_fix] if fixes else []) + ([num_sec] if num_sec else []) + last

    # ---- 1.71.0: the dashboard (the ops look's At a glance): the facts the page's filters drive, and its panels
    wk_all = weekly(runs, now, n_weeks, trim=False)       # the dashboard's line: every week of stigman_scorecard_weeks
    dashboard = _dashboard(good, by_id, base, wk_all, now, point, cfg, names, tot, ranked[:VIEW_MAX], hv,
                           [(c, _find(base, c) if base else None) for c in good], fixed, scans, [day_word(t) for t, r in wk_all])

    # ---- the workbook
    def cut(names):
        text = ", ".join(names)
        return text if len(text) <= XLSX_CELL else text[:XLSX_CELL].rsplit(", ", 1)[0] + " ... (%d in all)" % len(names)

    cora_row = ["How CORA is worked out (STIG Manager's CORA method): each CAT's share of Open or unassessed rules, weighted "
                "CAT I 10, CAT II 4, CAT III 1; Very High from 20 %, High from 10 %, Moderate above 0 %, Low when CAT I is 0 and "
                "CAT II and CAT III are under 5 %."]
    has_cora = bool(cora_all)
    cx = (lambda x: [x["pct"] if x else "-", x["rating"] if x else "-"]) if has_cora else (lambda x: [])      # noqa: E731
    xlsx = [{"name": "By collection", "columns": columns[:6] + ["Open now"] + (["CORA %", "Risk"] if has_cora else []) + ["Status"],
             "rows": [r[:5] + [r[5].replace("\n", ": ") if isinstance(r[5], str) else r[5]] +
                      [(r[2] + r[3] + r[4]) if isinstance(r[2], int) else "-"] + cx(cc[0]) + [r[7]] for r, cc in zip(rows, c_cora)]
                     + ([cora_row] if has_cora else []),
             # 1.62.0: the page's line as Excel's own - all open findings a week (CAT I is mostly 0: a flat line says little)
             "sparklines": [{"column": "Trend", "points": week_open + ([[]] if has_cora else [])}]},
            {"name": "By platform", "columns": p_cols[:6] + ["Open now"] + (["CORA %", "Risk"] if has_cora else []) + ["Status"],
             "rows": [r[:5] + [r[5].replace("\n", ": ") if isinstance(r[5], str) else r[5]] + [r[2] + r[3] + r[4]] + cx(cc[0]) + [r[7]]
                      for r, cc in zip(prow, p_cora)] + ([cora_row] if has_cora else []),
             "sparklines": [{"column": "Trend", "points": pweek + ([[]] if has_cora else [])}]},
            {"name": "Rules across hosts", "columns": ["Rule", "STIG ID", "Category", "What it checks", "Hosts open", "Weight", "Where", "Fix text"],
             "rows": [[a["sv"], a["version"], CAT_WORD[a["cat"]], a["title"], a["hosts"], a["weight"],
                       ", ".join("%s (%d)" % w for w in sorted(a["where"], key=lambda w: (-w[1], w[0].lower()))),
                       str((texts.get(a["sv"]) or {}).get("fix") or "")[:XLSX_CELL]] for a in ranked]},
            {"name": "Open rules by collection", "columns": ["Collection", "Rule", "STIG ID", "Category", "What it checks", "Hosts open", "Open on"],
             "rows": [[c["name"], r.get("sv", ""), r.get("version", ""), CAT_WORD.get(r.get("cat"), ""), r.get("title", ""), _n(r.get("count")),
                       cut(r.get("assets") or [])] for c in good for r in c.get("rules") or [] if isinstance(r, dict)]},
            # 1.68.0: the page's Findings and Hosts views, every row (the page stops at VIEW_MAX): a rule a row per host it
            # is open on (a filter in Excel finds a host's rules), a rule whose hosts were not listed one row that says so
            {"name": "Findings", "columns": ["Rule", "STIG ID", "Category", "What it checks", "Platform", "Host", "Collection"],
             "rows": [[a["sv"], a["version"], CAT_WORD[a["cat"]], a["title"], ", ".join(sorted(set(n for n in names if _key(n, cfg) in a["pf"])))]
                      + list(x) for a in sorted(ranked, key=lambda a: (a["cat"], -a["hosts"], a["sv"]))
                      for x in (sorted(set(hosts_of_rule.get(a["sv"]) or []), key=lambda x: (x[1].lower(), x[0].lower()))
                                or [("(not listed: stigman_scorecard_hosts)", ", ".join(sorted(w[0] for w in a["where"])))])]},
            {"name": "Hosts", "columns": ["Host", "Collection", "Platform", "CAT I", "CAT II", "CAT III", "Open", "Oldest review (UTC)"],
             "rows": [[h, c["name"], ", ".join(plats) or "-", cats[0], cats[1], cats[2], sum(cats),
                       (_utc(parse_time(oldest)).strftime("%Y-%m-%d") if parse_time(oldest) else "-")]
                      for c, h, stigs, cats, oldest, plats, rl in hv]},
            {"name": "Since last week", "columns": ["Collection", "Rule or host", "Category", "Change", "Open before", "Open now"],
             "rows": sheet_delta},
            {"name": "Fixed on host, still open", "columns": ["Host", "Collection", "Rule", "Category", "What it checks", "Scan (UTC)"],
             "rows": fixed}]
    if num_sec:
        xlsx.append({"name": "Open per week", "columns": num_sec["columns"], "rows": numbers})

    lines = [title] + ["%s: %s%s" % (t["label"], t["value"], " (%s)" % t["note"] if t.get("note") else "") for t in tiles]
    if not cora_all and good:
        job_only.append("CORA risk: not shown - STIG Manager's metrics do not give the counts by severity (assessmentsBySeverity), "
                        "or the collections were counted from the findings.")
    lines += ["%s: %s" % (r[0], ("CAT I %s, CAT II %s, CAT III %s, %s" % (r[2], r[3], r[4], str(r[5]).replace("\n", ": ")))) for r in rows[:len(good)]]
    lines += ["Platform %s: CAT I %s, CAT II %s, CAT III %s, %s" % (r[0], r[2], r[3], r[4], str(r[5]).replace("\n", ": ")) for r in prow]
    lines += notes_col + job_only
    if not fixes:                                 # 1.67.0: off the page, said here
        lines += list(fix_sec.get("lines") or [])
    lines += [str(x) for x in o.get("history") or [] if x]        # where the earlier points came from, in the job output too
    # the page's filter buttons (atlas and brief; site_report.js): a platform, a collection - when there are two to choose from
    facets = {}
    if len(shown) > 1 or len(good) > 1 or hostrows:
        facets = {"platforms": [{"key": _key(n, cfg), "name": n, "hue": _hue(n, cfg)} for n in shown] if len(shown) > 1 else [],
                  "collections": [{"key": "c%s" % c.get("id"), "name": c["name"]} for c in good] if len(good) > 1 else [],
                  "cats": [{"key": "k%d" % k, "name": CAT_WORD[k], "cat": k} for k in CATS],      # 1.68.0
                  "host": bool(hostrows),
                  "note": "The buttons choose the rows shown. The counts in a row stay as they are."}
    counts = dict(tot, collections=len(good), not_read=len(bad), fixed=len(fixed), weekly_points=n_points,
                  compared=bool(base), rules=len(ranked), platforms=len(shown),
                  by_platform=dict((r[0], {"assets": r[1], "cat1": r[2], "cat2": r[3], "cat3": r[4]}) for r in prow))
    if cora_all:
        counts["cora"] = {"pct": cora_all["pct"], "rating": cora_all["rating"]}
    return {"ok": True, "error": "", "title": title, "status": status, "subtitle": subtitle, "tiles": tiles, "sections": sections, "web": web,
            "facets": facets, "dashboard": dashboard,
            "notes": notes, "xlsx": xlsx, "lines": lines, "fixed_rows": fixed,      # 1.67.0 part C: the site_findings artifact
            "counts": counts}


def _worst_of(statuses):
    best = ""
    for s in statuses:
        if WORST.get(s, 0) > WORST.get(best, 0):
            best = s
    return best


# ---- the scorecard and the checklist import, one report --------------------------------------------------
def _sheets(report):
    """The import report's tables as sheets (as report_xlsx_sheets does for a report on its own)."""
    return [{"name": s.get("title") or "Table", "columns": list(s["columns"]), "rows": list(s.get("rows") or [])}
            for s in (report or {}).get("sections") or [] if isinstance(s, dict) and s.get("columns")]


def stig_scorecard_join(card, imp=None, mode="import and scorecard", src="", empty=False):
    """One report of the scorecard (stig_scorecard's result) and the checklist import's (stig_ckl_report's): the
    scorecard's tiles and sections first, then the import's as they are - nothing of it left out. mode "scorecard": the
    scorecard alone. empty: the drop folder had no checklist this run - one line instead of the import's report.
    -> {report, web, xlsx}"""
    card = card or {}
    with_import = mode != "scorecard" and bool(imp) and not empty
    tail = [card["notes"]] if card.get("notes") else []
    status, title, subtitle = card.get("status") or "info", card.get("title") or "STIG compliance", card.get("subtitle") or ""
    tiles = list(card.get("tiles") or [])
    extra = []
    if with_import:
        if WORST.get(imp.get("status"), 0) > WORST.get(status, 0):
            status = imp["status"]
        # the title stays the compliance sentence; the import's state is the line under it (1.66.2: an import error in
        # the title read as nonsense)
        subtitle = ". ".join(x for x in (imp.get("title") or "Checklist import", subtitle, imp.get("subtitle") or "") if x)
        tiles += list(imp.get("summary") or [])
        extra = list(imp.get("sections") or [])
    elif mode != "scorecard":
        extra = [{"title": "Checklist import", "status": "ok",
                  "lines": ["No checklists to import this run (%s)" % (src or "the drop folder")]}]
    base = {"title": title, "status": status, "subtitle": subtitle, "summary": tiles}
    if imp and imp.get("footer") and with_import:
        base["footer"] = imp["footer"]
    report = dict(base, sections=list(card.get("sections") or []) + extra)        # 1.68.0: How the scorecard counts - the website's
    wb = dict(base, facets=card["facets"]) if card.get("facets") else base
    if card.get("dashboard"):                       # 1.71.0: the ops look's At a glance (the other looks leave it)
        wb = dict(wb, dashboard=card["dashboard"])
    web = _scorecard_web(wb, list(card["web"]) + extra + tail) if card.get("web") else {}
    return {"report": report, "web": web, "xlsx": list(card.get("xlsx") or []) + (_sheets(imp) if with_import else [])}


def _scorecard_web(base, sections):
    """The website's document: the report with the sparkline column. A function of its own, so tests/report_fit_docs.py
    keeps it (it keeps what a filter's function returns) and tests/test_report_fit.py measures the tables with their lines."""
    return dict(base, sections=sections)


class FilterModule(object):
    def filters(self):
        return {"stig_scorecard_point": stig_scorecard_point, "stig_scorecard_runs": stig_scorecard_runs, "stig_platform": stig_platform,
                "stig_scorecard": stig_scorecard, "stig_scorecard_join": stig_scorecard_join}
