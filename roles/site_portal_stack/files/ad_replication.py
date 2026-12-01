"""The AD report's replication views, using one saved run and the portal's map settings."""
import collections
from hashlib import sha256
from html import escape as _escape
import re

import ad_repl_filters as report
import site_ad_layer as layer
import site_swis
from site_time import local as local_time

try:
    import wall_model as _wm
except ImportError:  # pragma: no cover - isolated import test in test_portal_ad.py
    _wm = None

try:
    import wall_health as _wh
except ImportError:  # pragma: no cover - isolated import test in test_portal_ad.py
    _wh = None

_SITE_CODE_RE = re.compile(r"[a-z]{2}[0-9]{2}", re.I | re.ASCII)
_DC_SHORT_RE = re.compile(r"^ad(?:ir)?(?=dc)", re.I)
_DEFAULT_SITE_ORDER = ["de02", "it03", "dj", "us"]


def _site_code_of(name):
    if _wm is not None:
        return _wm.site_code_of(name)
    code = str(name or "").split(".", 1)[0][2:6]
    return code.lower() if _SITE_CODE_RE.fullmatch(code) else None


def _ad_site_code(name, raw_site=""):
    c = _site_code_of(name)
    if c:
        return c
    s = str(raw_site or "").strip().lower()
    return s or "??"


def _dc_short(name):
    host = str(name or "").split(".", 1)[0]
    if _site_code_of(name):
        tail = _DC_SHORT_RE.sub("", host[6:])
        return tail or host
    return host


def _order_sites(codes, site_order=None):
    if _wm is not None:
        return _wm.order_sites(codes, site_order)
    order = [str(x or "").strip().lower() for x in (site_order if site_order is not None else _DEFAULT_SITE_ORDER) if str(x or "").strip()]

    def _key(code):
        low = str(code or "").strip().lower()
        if not low or low == "??":
            return (2, 0, low)
        for idx, pref in enumerate(order):
            if low == pref or low.startswith(pref):
                return (0, idx, low)
        return (1, 0, low)

    seen = {}
    for c in codes or ():
        s = str(c or "").strip()
        if s and s.casefold() not in seen:
            seen[s.casefold()] = s
    return sorted(seen.values(), key=_key)


def _parse_coords(raw):
    if _wh is not None:
        return _wh.parse_site_map_coords(raw)
    if not isinstance(raw, dict):
        return {}, []
    out = {}
    for k, v in raw.items():
        name = str(k or "").strip()
        if not name:
            continue
        la = lo = None
        if isinstance(v, (list, tuple)) and len(v) == 2:
            la, lo = v[0], v[1]
        elif isinstance(v, dict):
            low = {str(kk).strip().lower(): vv for kk, vv in v.items()}
            la = low.get("lat", low.get("latitude"))
            lo = low.get("lon", low.get("longitude"))
        try:
            laf, lof = float(la), float(lo)
        except (TypeError, ValueError):
            continue
        if -90 <= laf <= 90 and -180 <= lof <= 180 and (abs(laf) >= 1e-6 or abs(lof) >= 1e-6):
            out[name.casefold()] = {"name": name, "coord": (round(laf, 4), round(lof, 4))}
    return out, []


def escape(value):
    """1.131.0 (Neon #4): a NULL or non-text value from the report database is text here - never an AttributeError"""
    return _escape("" if value is None else str(value))


def map_data(dcs, links, at, opts, scale):
    site_of, members, nodes, _ = layer.index(dcs)
    places = opts.get("sites") or {}
    aliases = opts.get("ad_site_map") or {}
    names = {s for s in places if "*" not in s and "?" not in s}
    for s in list(members) + list(aliases.values()):
        if site_swis.place(places, s) and not any(n.lower() == s.lower() for n in names):
            names.add(s)
    matched = layer.match(members, members, nodes, {"names": sorted(names)}, aliases)
    sites = []
    for s in sorted(members, key=str.lower):
        name = matched[s][0]
        pos = site_swis.place(places, name) if name else None
        coords = None
        if isinstance(pos, dict):
            lat, lon = site_swis._num(pos.get("lat")), site_swis._num(pos.get("lon"))
            if lat is not None and lon is not None and abs(lat) <= 90 and abs(lon) <= 180:
                coords = [lat, lon]
        sites.append({"n": s, "dcs": sorted(members[s]), "nm": name, "p": coords})
    between, inside = layer.pairs(links, site_of, at, scale)
    return {"sites": sites, "links": [dict(p, a=a, b=b, nma=matched[a][0], nmb=matched[b][0])
                                      for (a, b), p in sorted(between.items())],
            "inside": {s: [dict(p, a=a, b=b) for (a, b), p in sorted(pr.items())] for s, pr in inside.items()},
            "scale": scale, "placed_by": bool(places), "wan_read": False}


def _build_site_model(dcs, ordered, scale, site_map_coords=None, site_order=None, fallback_places=None):
    """Build Neon A + Codex A site-grouped replication model using site_code_of / order_sites / portal_site_map_coords."""
    parsed_coords, _ = _parse_coords(site_map_coords)
    if not parsed_coords and isinstance(fallback_places, dict):
        parsed_coords, _ = _parse_coords(fallback_places)

    dc_by_id = {}
    site_dcs = collections.defaultdict(list)
    for d in dcs:
        dc_id = str(d.get("dc_id") or d.get("dc") or "").lower()
        name = str(d.get("dc") or dc_id)
        sc = _ad_site_code(name, d.get("site"))
        row = {
            "id": dc_id,
            "name": name,
            "short": _dc_short(name),
            "site": sc,
            "read": bool(d.get("read")),
            "repl_read": bool(d.get("repl_read")),
            "status": str(d.get("now") or "unknown"),
            "worst": str(d.get("worst") or ""),
        }
        dc_by_id[dc_id] = row
        site_dcs[sc].append(row)

    ordered_sites = _order_sites(list(site_dcs.keys()), site_order)
    site_rank = {c: idx for idx, c in enumerate(ordered_sites)}

    def _norm_st(st):
        s = str(st or "").lower()
        if s == "critical":
            return "crit"
        if s in ("warning", "low"):
            return "warn"
        if s == "ok":
            return "ok"
        if s == "stale":
            return "stale"
        return "unknown"

    def _eval_ad_status(statuses, incomplete=False, board_stale=False):
        """Aggregate AD pair/DC statuses through shared wall_model.evaluate_members semantics."""
        if _wm is not None:
            to_mem = {"crit": "down", "warn": "warn", "ok": "up"}
            members = [{"name": str(i), "status": to_mem.get(st, "stale")} for i, st in enumerate(statuses or ())]
            ev = _wm.evaluate_members(members, 0.0, board_stale=board_stale, incomplete=incomplete)
            return {"down": "crit", "warn": "warn", "up": "ok"}.get(ev["status"], "stale" if board_stale else "unknown")
        if board_stale:
            return "stale"
        sts = list(statuses or ())
        if "crit" in sts:
            return "crit"
        if "warn" in sts:
            return "warn"
        if incomplete or any(s not in ("ok",) for s in sts) or not sts:
            return "unknown"
        return "ok"

    st_order = {"crit": 0, "warn": 1, "stale": 2, "unknown": 3, "ok": 4}
    pairs = []
    for p in ordered:
        src_id = str(p.get("src_id") or "").lower()
        dst_id = str(p.get("dst_id") or "").lower()
        src_info = dc_by_id.get(src_id) or {}
        dst_info = dc_by_id.get(dst_id) or {}
        src_name = str(p.get("frm") or src_info.get("name") or src_id)
        dst_name = str(p.get("to") or dst_info.get("name") or dst_id)
        ss = src_info.get("site") or _ad_site_code(src_name)
        ds = dst_info.get("site") or _ad_site_code(dst_name)
        age_h = p.get("age")
        lag_min = round(float(age_h) * 60.0, 1) if age_h is not None else None
        st = _norm_st(p.get("st"))
        dst_unread = bool(dst_info and (not dst_info.get("read") or not dst_info.get("repl_read")))
        if st == "ok" and dst_unread:
            st = "unknown"
        parts = []
        for x in p.get("partitions") or []:
            x_age = x.get("age")
            x_lag = round(float(x_age) * 60.0, 1) if x_age is not None else None
            x_err = report._err(x.get("error")) or x.get("error") or ""
            parts.append({
                "nc": str(x.get("nc") or x.get("nc_dn") or "Domain"),
                "nc_dn": str(x.get("nc_dn") or x.get("nc") or ""),
                "status": _norm_st(x.get("st")),
                "lag_min": x_lag,
                "failures": int(x.get("failures") or 0),
                "last_success": str(x.get("last_success") or ""),
                "last_failure": str(x.get("last_failure") or ""),
                "error": x_err,
            })
        pairs.append({
            "panel_id": panel_id(src_id, dst_id),
            "src_id": src_id,
            "dst_id": dst_id,
            "src": src_name,
            "dst": dst_name,
            "src_short": src_info.get("short") or _dc_short(src_name),
            "dst_short": dst_info.get("short") or _dc_short(dst_name),
            "src_site": ss,
            "dst_site": ds,
            "status": st,
            "raw_status": str(p.get("st") or "unknown"),
            "lag_min": lag_min,
            "failures": int(p.get("failures") or 0),
            "error": report._err(p.get("error")) or p.get("error") or "",
            "last_success": str(p.get("ls_local") or ""),
            "partitions": parts,
        })

    pairs.sort(key=lambda p: (
        st_order.get(p["status"], 9),
        -int(p["failures"] or 0),
        -(p["lag_min"] if p["lag_min"] is not None else -1.0),
        p["src"].lower(),
        p["dst"].lower(),
    ))

    site_incomplete = {
        sc: any((not d["read"] or not d["repl_read"]) for d in (site_dcs.get(sc) or ()))
        for sc in ordered_sites
    }

    site_pair_groups = collections.defaultdict(list)
    for p in pairs:
        site_pair_groups[(p["src_site"], p["dst_site"])].append(p)

    site_pairs = {}
    corridor_groups = collections.defaultdict(list)
    for (ss, ds), plist in site_pair_groups.items():
        plist.sort(key=lambda p: (st_order.get(p["status"], 9), -int(p["failures"] or 0), -(p["lag_min"] if p["lag_min"] is not None else -1.0)))
        key = "%s>%s" % (ss, ds)
        lags = [p["lag_min"] for p in plist if p["lag_min"] is not None]
        dst_incomplete = site_incomplete.get(ds, False)
        agg_st = _eval_ad_status([p["status"] for p in plist], incomplete=dst_incomplete)
        agg_raw_st = plist[0]["raw_status"] if agg_st == plist[0]["status"] else {"crit": "critical", "warn": "warning", "ok": "ok"}.get(agg_st, "unknown")
        site_pairs[key] = {
            "key": key,
            "src_site": ss,
            "dst_site": ds,
            "status": agg_st,
            "raw_status": agg_raw_st,
            "max_lag_min": max(lags) if lags else None,
            "failures": max((int(p["failures"] or 0) for p in plist), default=0),
            "pair_count": len(plist),
            "lead_panel_id": plist[0]["panel_id"],
            "lead_src": plist[0]["src"],
            "lead_dst": plist[0]["dst"],
            "pairs": plist,
        }
        if ss != ds:
            a, b = sorted((ss, ds), key=lambda c: (site_rank.get(c, 9999), c))
            corridor_groups[(a, b)].extend(plist)

    sites = []
    site_placed = {}
    for sc in ordered_sites:
        members = sorted(site_dcs.get(sc) or [], key=lambda d: d["name"].lower())
        read_cnt = sum(1 for d in members if d["read"])
        repl_cnt = sum(1 for d in members if d["repl_read"])
        rel_pairs = [p for p in pairs if p["dst_site"] == sc or p["src_site"] == sc]
        lags = [p["lag_min"] for p in rel_pairs if p["lag_min"] is not None]
        dc_sts = ["crit" if not d["read"] else ("unknown" if not d["repl_read"] else "ok") for d in members]
        pair_sts = [p["status"] for p in rel_pairs]
        worst_st = _eval_ad_status(dc_sts + pair_sts, incomplete=(not members or repl_cnt < len(members)))
        coord_entry = parsed_coords.get(sc.casefold())
        placed = bool(coord_entry)
        lat, lon = coord_entry["coord"] if coord_entry else (None, None)
        site_placed[sc] = placed
        sites.append({
            "code": sc,
            "label": sc.upper(),
            "dc_count": len(members),
            "read_count": read_cnt,
            "repl_read_count": repl_cnt,
            "dcs": [d["name"] for d in members],
            "worst": worst_st,
            "max_lag_min": max(lags) if lags else None,
            "placed": placed,
            "lat": lat,
            "lon": lon,
        })

    corridors = []
    for (a, b), plist in sorted(corridor_groups.items(), key=lambda kv: (site_rank.get(kv[0][0], 9999), site_rank.get(kv[0][1], 9999))):
        plist.sort(key=lambda p: (st_order.get(p["status"], 9), -int(p["failures"] or 0), -(p["lag_min"] if p["lag_min"] is not None else -1.0)))
        lags = [p["lag_min"] for p in plist if p["lag_min"] is not None]
        dir_sts = [site_pairs[k]["status"] for k in ("%s>%s" % (a, b), "%s>%s" % (b, a)) if k in site_pairs]
        cor_st = _eval_ad_status(dir_sts or [p["status"] for p in plist], incomplete=bool(site_incomplete.get(a) or site_incomplete.get(b)))
        corridors.append({
            "a": a,
            "b": b,
            "status": cor_st,
            "max_lag_min": max(lags) if lags else None,
            "failures": max((int(p["failures"] or 0) for p in plist), default=0),
            "pair_count": len(plist),
            "both_placed": bool(site_placed.get(a) and site_placed.get(b)),
        })

    all_lags = [p["lag_min"] for p in pairs if p.get("lag_min") is not None]
    max_lag_failing = any(
        (p.get("lag_min") is None and int(p.get("failures") or 0) > 0)
        or any(pt.get("lag_min") is None and int(pt.get("failures") or 0) > 0 for pt in (p.get("partitions") or ()))
        for p in pairs
    )
    return {
        "sites": sites,
        "site_pairs": site_pairs,
        "corridors": corridors,
        "pairs": pairs,
        "max_lag_min": None if max_lag_failing else (max(all_lags) if all_lags else None),
        "max_lag_failing": max_lag_failing,
        "site_order": _order_sites(ordered_sites, site_order),
        "limits": {
            "warn_min": round(float(scale.get("warn", 6.0)) * 60.0, 1),
            "crit_min": round(float(scale.get("crit", 24.0)) * 60.0, 1),
        },
    }


def shape(dcs, links, at, opts, tz, site_map_coords=None, site_order=None):
    scale = layer.scale(opts.get("ad_scale"))
    settings = dict(scale, tsl=0, max_dcs=max(1, int(opts.get("ad_repl_matrix_max_dcs", report.FIT_COLS))))
    population = [dict(name=d["dc"], site=d["site"], read=d["repl_read"], why=d["worst"]) for d in dcs]
    site_of = {d["dc_id"]: d["site"] for d in dcs}
    pairs = report._pairs({"links": links}, report._ad.parse_time(at), settings, tz, saved=True)
    matrix = report._matrix(population, pairs, settings, site_of, portal=True)
    ordered = sorted(pairs.values(), key=lambda p: (report.RANK[p["st"]], -(p["age"] if p["age"] is not None else 1e9),
                                                    p["src_id"], p["dst_id"]))
    site_model = _build_site_model(
        dcs, ordered, scale,
        site_map_coords=site_map_coords,
        site_order=site_order,
        fallback_places=opts.get("sites"),
    )
    return {"matrix": matrix, "ordered": ordered, "site_of": site_of,
            "map": map_data(population, links, at, opts, scale), "tz": tz,
            "site_model": site_model}


def panel_id(src, dst):
    return "ad-p-" + sha256((src + "\0" + dst).encode()).hexdigest()[:20]


def state_value(st, value, stale):
    state = "unknown" if stale or st not in report.WORD else st
    return '<span class="adp-state s-%s" title="%s">%s</span>' % (
        state, "Stale" if stale else report.WORD.get(state, "Not read"), "?" if stale else escape(value))


def _fmt_lag_short(lag_min):
    if lag_min is None:
        return "—"
    if lag_min >= 60:
        return "%dh" % round(lag_min / 60.0)
    return "%dm" % round(lag_min)


def grid(mx, stale, site_model=None):
    """Render compact zero-side-scroll Site x Site grid (script-free fallback; no wide DC matrix)."""
    sm = site_model or {}
    sites = sm.get("sites") or []
    if not sites:
        return '<p class="muted">No replication sites in this run.</p>'
    site_pairs = sm.get("site_pairs") or {}
    unread_sites = [s for s in sites if s.get("repl_read_count", 0) < s.get("dc_count", 0)]
    dense_cls = " dense" if len(sites) > 8 else ""
    out = ['<div class="tw adp-grid adp-site-grid%s"><table aria-label="Replication matrix"><thead>' % dense_cls]
    out.append('<tr><th scope="col" class="corner">Src ↓ Dst →</th>%s</tr></thead><tbody>' % "".join(
        '<th scope="col" title="%s">%s</th>' % (escape(s["label"]), escape(s["label"])) for s in sites))
    unread = {}
    for sr in sites:
        out.append('<tr><th scope="row" class="rh">%s</th>' % escape(sr["label"]))
        for ds in sites:
            key = "%s>%s" % (sr["code"], ds["code"])
            agg = site_pairs.get(key)
            if not agg:
                dst_unread = ds.get("repl_read_count", 0) < ds.get("dc_count", 0)
                if stale or dst_unread:
                    value = state_value("unknown", "?", True if stale else False)
                    pkey = panel_id("", ds["label"])
                    unread[pkey] = ds
                    value = '<a href="#%s" aria-label="%s">%s</a>' % (pkey, escape("%s to %s not read" % (sr["label"], ds["label"])), value)
                    out.append("<td>%s</td>" % value)
                else:
                    out.append('<td class="adp-none" title="Not replication partners">·</td>')
                continue
            agg_st = agg.get("status") or "unknown"
            if agg_st == "ok":
                disp_st = "ok"
            elif agg_st == "crit":
                disp_st = "critical"
            elif agg_st == "warn":
                disp_st = "low" if agg.get("raw_status") == "low" else "warning"
            else:
                disp_st = "unknown"
            txt = "?" if disp_st == "unknown" else ("—" if agg.get("max_lag_min") is None else _fmt_lag_short(agg["max_lag_min"]))
            value = state_value(disp_st, txt, stale)
            label = "%s to %s, %s" % (sr["label"], ds["label"], "stale" if stale else report.WORD.get(disp_st, "Not read"))
            value = '<a href="#%s" aria-label="%s">%s</a>' % (agg["lead_panel_id"], escape(label), value)
            out.append("<td>%s</td>" % value)
        out.append("</tr>")
    out.append("</tbody></table></div>")
    for pkey, ds in unread.items():
        first_dc = (ds.get("dcs") or [ds["label"]])[0]
        out.append('<aside class="card adp-panel" id="%s" tabindex="-1"><h3>%s · Not read</h3>'
                   '<a class="adp-close" href="#ad-replication" aria-label="Close details">×</a>'
                   '<p>The job could not read all inbound replication at this destination.</p>%s</aside>' %
                   (pkey, escape(ds["label"]), verify(first_dc)))
    return "".join(out)


def verify(dst):
    return ('<p class="adp-command"><code>repadmin /showrepl %s /verbose</code>'
            ' <button type="button" class="adp-copy" hidden>Copy</button></p>' % escape(dst))


def details(pair, tz, stale, incomplete=False):
    src, dst = pair["src_id"], pair["dst_id"]
    out = ['<aside class="card adp-panel" id="%s" tabindex="-1"><h3>%s → %s</h3>'
           '<a class="adp-close" href="#ad-replication" aria-label="Close link details">×</a>'
           '<div class="tw"><table><thead><tr><th>Partition (worst first)</th><th>State</th><th>Last success</th><th>Last failure</th>'
           '<th>Failures in a row</th><th>Error code and text</th></tr></thead><tbody>' %
           (panel_id(src, dst), escape(pair["frm"]), escape(pair["to"]))]
    for x in pair["partitions"]:
        last = local_time(x["last_success"], tz) if x["last_success"] else "Never"
        failure = local_time(x["last_failure"], tz) if x["last_failure"] else "—"
        error = report._err(x["error"]) or x["error"] or "—"
        if error.isdecimal() and error != "0":
            error += " (description unavailable)"
        x_st = "unknown" if (incomplete and x["st"] == "ok") else x["st"]
        out.append('<tr><th scope="row">%s</th><td>%s</td><td>%s</td><td>%s</td><td>%d</td><td>%s</td></tr>' %
                   (escape(x.get("nc_dn") or x.get("nc") or "unknown partition"), state_value(x_st, report.WORD.get(x_st, "Not read"), stale),
                    escape(last), escape(failure), x["failures"], escape(error)))
    out.extend(["</tbody></table></div>", verify(dst), "</aside>"])
    return "".join(out)


def matrix_html(data, stale):
    mx, scale = data["matrix"], data["map"]["scale"]
    sm = data.get("site_model") or {}
    out = ['<div class="adp-rep-body">']
    if not mx["cols"] and not data["ordered"] and not sm.get("sites"):
        return '<p class="muted">No replication data in this run.</p>'
    out.append('<input type="radio" class="adp-choice" name="ad-view" id="ad-grid-view" checked>'
               '<label for="ad-grid-view">Site matrix</label> '
               '<input type="radio" class="adp-choice" name="ad-view" id="ad-list-view">'
               '<label for="ad-list-view">Links, worst first</label><div class="adp-matrix-view">')
    bands = [("ok", "OK")]
    if scale["low"]:
        bands.append(("low", "Low ≥%g h" % scale["low"]))
    bands.extend([("warning", "Warning ≥%g h or failing" % scale["warn"]), ("critical", "Critical ≥%g h" % scale["crit"])])
    out.append('<p class="adp-key">%s <span>? not read</span> <span>· not partners</span> <span>— never replicated</span></p>' %
               " ".join('<span class="%s">%s</span>' % ("muted" if stale else "c-" + s, t) for s, t in bands))
    out.append(grid(mx, stale, site_model=sm))
    out.append('<p class="muted">Site × site worst lag across DC pairs. Select a cell or link for DC pairs and partitions.</p></div>')
    out.append('<div class="tw adp-list-view"><table><thead><tr><th>Source → destination</th><th>Sites</th><th>State</th>'
               '<th>Last success</th><th>Failures in a row</th><th>Error</th></tr></thead><tbody>')
    pair_model_st = {(p["src_id"], p["dst_id"]): p["status"] for p in (sm.get("pairs") or ())}
    for p in data["ordered"]:
        key = p["src_id"], p["dst_id"]
        sites = " → ".join(data["site_of"].get(k) or report.NO_SITE for k in key)
        eff_st = "unknown" if (p["st"] == "ok" and pair_model_st.get(key) in ("unknown", "stale")) else p["st"]
        out.append('<tr><td><a href="#%s">%s → %s</a></td><td>%s</td><td>%s</td><td>%s</td><td>%d</td><td>%s</td></tr>' %
                   (panel_id(*key), escape(p["frm"]), escape(p["to"]), escape(sites),
                    state_value(eff_st, report.WORD.get(eff_st, "Not read"), stale), escape(p.get("ls_local") or "Never"),
                    p["failures"], escape(report._err(p["error"]) or "—")))
    out.append("</tbody></table></div>")
    for p in data["ordered"]:
        key = p["src_id"], p["dst_id"]
        out.append(details(p, data["tz"], stale, incomplete=(pair_model_st.get(key) in ("unknown", "stale"))))
    return "".join(out) + "</div>"
