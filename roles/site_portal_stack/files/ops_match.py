"""1.144.0: Live ESXi / VMware <-> NetApp ONTAP datastore-to-volume/LUN matching and Operations ESXi model.
Reads strictly from the portal's live collector view, wall_model, and NetappLive.shown_model.
Missing or stale data is always grey 'not read' (severity 'unknown'), never green.
Standard library only."""
import datetime
import re

NETAPP_NAA = "naa.600a0980"
SEV_RANK = {"critical": 0, "warning": 1, "unknown": 2, "ok": 3}

ERRORS = {
    "SA-ANCC-01": ("Wall model unavailable", "The ops-center wall collector or model could not be read."),
    "SA-ANCC-02": ("Network map feed unavailable", "SolarWinds network map data is disabled, missing, or not yet read."),
    "SA-ANCC-03": ("Invalid service/site source rule", "portal_wall_service_from and portal_wall_site_from must be group:<glob> or property:<name>."),
    "SA-ANCC-04": ("Invalid service priority setting", "portal_wall_service_priority values must be 1, 2, or 3."),
    "SA-OPS-01": ("vCenter live inventory not read", "No current vCenter collector feed is available; ESXi hosts and datastores stay grey."),
    "SA-OPS-02": ("ONTAP live inventory not read", "No current ONTAP collector feed is available; datastore backing stays unmatched."),
}


def coded_error(code, cause=""):
    """Return a short coded error dict with explicit Cause line and doc anchor."""
    title, default_cause = ERRORS.get(code, ("Operations check failed", "Unknown error"))
    c = str(cause or default_cause).strip()
    doc = "docs/SITE_PORTAL.md#%s" % str(code).lower()
    return {"code": code, "title": title, "cause": c, "doc": doc, "text": "%s: %s. Cause: %s See %s" % (code, title, c, doc)}


def serial_to_naa(serial):
    """ONTAP LUN serial_number -> lowercase naa.600a0980 + ASCII hex."""
    s = str(serial or "").strip()
    if not s:
        return ""
    return (NETAPP_NAA + s.encode("ascii", "replace").hex()).lower()


def naa_to_serial(naa_id):
    """naa.600a0980... -> decoded ASCII serial number, or '' for non-NetApp / invalid NAA."""
    n = str(naa_id or "").strip().lower()
    if not n.startswith(NETAPP_NAA):
        return ""
    hex_part = n[len(NETAPP_NAA):]
    if not hex_part or len(hex_part) % 2 != 0:
        return ""
    try:
        return bytes.fromhex(hex_part).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return ""


def norm_path(path):
    """Normalize an NFS export or ONTAP junction path for exact comparison."""
    p = str(path or "").strip()
    if not p:
        return ""
    p = re.sub(r"/+", "/", p)
    if not p.startswith("/"):
        p = "/" + p
    if len(p) > 1:
        p = p.rstrip("/")
    return p


def _host_tokens(hosts, resolve=None):
    tokens = set()
    raw = [str(h or "").strip() for h in (hosts or ()) if str(h or "").strip()]
    for h in raw:
        tokens.add(h.lower())
    if resolve is not None and raw:
        try:
            for resolved in resolve(raw) or ():
                rs = str(resolved or "").strip().lower()
                if rs:
                    tokens.add(rs)
        except Exception:  # pylint: disable=broad-except
            pass
    return tokens


def _protocol_label(ds_type, is_san):
    t = str(ds_type or "").strip().upper()
    if not is_san:
        if "41" in t or "4.1" in t:
            return "NFS 4.1"
        if "4" in t:
            return "NFS 4"
        return "NFS"
    return "VMFS"


def _lif_index(ontap_lifs):
    """Build (cluster, svm) -> [ip] index from ONTAP LIF records (exact cluster + SVM)."""
    by_cl_svm = {}
    for item in ontap_lifs or ():
        if not isinstance(item, dict):
            continue
        svm = str(item.get("svm") or "").strip()
        ip = str(item.get("ip") or item.get("address") or "").strip()
        cl = str(item.get("cluster") or "").strip()
        if not svm or not ip:
            continue
        by_cl_svm.setdefault((cl, svm), []).append(ip)
    return by_cl_svm


def match_datastore(ds, ontap_volumes, ontap_luns, ontap_lifs, resolve=None):
    """Match one vCenter datastore dict against live ONTAP volumes, LUNs, and SVM data LIFs.
    NFS: datastore NFS server+path vs SVM data LIF + volume junction path.
    VMFS: datastore extent naa.600a0980 + decoded LUN serial vs ONTAP LUN serial_number.
    Returns {matched: True, ...} or {matched: False, reason: '...'}."""
    ds_type = str(ds.get("type") or "").strip()
    ds_tl = ds_type.lower()
    nas_hosts = [str(h or "").strip() for h in (ds.get("nas_hosts") or ()) if str(h or "").strip()]
    nas_path = norm_path(ds.get("nas_path") or "")
    extents = [str(x or "").strip().lower() for x in (ds.get("vmfs_extents") or ()) if str(x or "").strip()]

    is_nfs = ds_tl.startswith("nfs") or (not ds_tl.startswith("vmfs") and bool(nas_hosts or nas_path))
    is_vmfs = ds_tl.startswith("vmfs") or (not is_nfs and bool(extents))

    if is_nfs:
        if not nas_hosts or not nas_path:
            return {"matched": False, "reason": "NFS server or export path not read from vCenter"}
        if ontap_volumes is None:
            return {"matched": False, "reason": "ONTAP volumes not read"}
        if ontap_lifs is None:
            return {"matched": False, "reason": "SVM data LIFs not read from ONTAP"}
        by_cl_svm = _lif_index(ontap_lifs)
        if not by_cl_svm:
            return {"matched": False, "reason": "SVM data LIFs not read from ONTAP"}

        j_hits = []
        for v in ontap_volumes:
            if not isinstance(v, dict):
                continue
            if v.get("is_svm_root") is True or v.get("is_node_root") is True:
                continue
            jp = norm_path(v.get("junction") or v.get("nas_path") or "")
            if jp and jp == nas_path:
                j_hits.append(v)
        if not j_hits:
            return {"matched": False, "reason": "No ONTAP volume matches junction path %s" % nas_path}

        host_tokens = _host_tokens(nas_hosts, resolve=resolve)
        matched = []
        for v in j_hits:
            cl = str(v.get("cluster") or "").strip()
            svm = str(v.get("svm") or "").strip()
            lifs = by_cl_svm.get((cl, svm), [])
            hit_ip = next((ip for ip in lifs if ip.lower() in host_tokens), "")
            if hit_ip:
                matched.append((v, hit_ip))
        if not matched:
            return {"matched": False, "reason": "NFS server %s does not match any SVM data LIF" % ", ".join(nas_hosts[:2])}
        # Deduplicate by (cluster, svm, volume)
        uniq = {}
        for v, hit_ip in matched:
            vname = str(v.get("volume") or v.get("name") or "")
            key = (str(v.get("cluster") or ""), str(v.get("svm") or ""), vname)
            uniq.setdefault(key, (v, hit_ip))
        if len(uniq) > 1:
            return {"matched": False, "reason": "Ambiguous NFS match (multiple volumes)"}
        v, hit_ip = next(iter(uniq.values()))
        vname = str(v.get("volume") or v.get("name") or "")
        return {
            "matched": True,
            "protocol": _protocol_label(ds_type, False),
            "is_san": False,
            "cluster": str(v.get("cluster") or ""),
            "address": str(v.get("address") or ""),
            "svm": str(v.get("svm") or ""),
            "volume": vname,
            "lun": "",
            "aggr": str(v.get("aggr") or ""),
            "proof": "LIF %s + %s" % (hit_ip, nas_path),
        }

    if is_vmfs:
        if not extents:
            return {"matched": False, "reason": "VMFS extent NAA not read from vCenter"}
        uniq_extents = set(extents)
        if len(uniq_extents) > 1:
            return {"matched": False, "reason": "Multi-extent VMFS spans %d LUNs" % len(uniq_extents)}
        netapp_ext = [e for e in extents if e.startswith(NETAPP_NAA)]
        if not netapp_ext:
            return {"matched": False, "reason": "Local or non-NetApp extent (non-NetApp NAA prefix)"}
        if ontap_luns is None:
            return {"matched": False, "reason": "ONTAP LUNs not read"}
        lun_by_naa = {}
        for l_ in ontap_luns:
            if not isinstance(l_, dict):
                continue
            naa = str(l_.get("naa") or serial_to_naa(l_.get("serial")) or "").strip().lower()
            if naa:
                lun_by_naa.setdefault(naa, []).append(l_)
        hits = []
        for ext in netapp_ext:
            for l_ in lun_by_naa.get(ext, ()):
                hits.append((ext, l_))
        if not hits:
            ser = naa_to_serial(netapp_ext[0])
            return {"matched": False, "reason": "No ONTAP LUN matches extent serial %s" % (ser or netapp_ext[0])}
        uniq = {}
        for ext, l_ in hits:
            lname = lun_rel(l_.get("path") or l_.get("lun") or l_.get("name"), l_.get("volume"))      # qtree/lun inside its volume
            key = (str(l_.get("cluster") or ""), str(l_.get("svm") or ""), str(l_.get("volume") or ""), lname)
            uniq.setdefault(key, (ext, l_, lname))
        if len(uniq) > 1:
            return {"matched": False, "reason": "Ambiguous VMFS match (spans %d LUNs)" % len(uniq)}
        ext, l_, lname = next(iter(uniq.values()))
        cl = str(l_.get("cluster") or "")
        svm = str(l_.get("svm") or "")
        vol = str(l_.get("volume") or "")
        aggr = str(l_.get("aggr") or "")
        if not aggr and ontap_volumes:
            for v in ontap_volumes:
                if not isinstance(v, dict):
                    continue
                if str(v.get("cluster") or "") == cl and str(v.get("svm") or "") == svm and str(v.get("volume") or v.get("name") or "") == vol:
                    aggr = str(v.get("aggr") or "")
                    if aggr:
                        break
        ser = str(l_.get("serial") or naa_to_serial(ext) or "")
        return {
            "matched": True,
            "protocol": "VMFS",
            "is_san": True,
            "cluster": cl,
            "address": str(l_.get("address") or ""),
            "svm": svm,
            "volume": vol,
            "lun": lname,
            "aggr": aggr,
            "proof": "serial %s" % (ser or ext),
        }

    return {"matched": False, "reason": "Unsupported datastore type (%s) or backing not read" % (ds_type or "unknown")}


def match_all(vc_datastores, ontap_volumes, ontap_luns, ontap_lifs, resolve=None):
    """Match all datastores against live ONTAP inventories.
    Returns (ds_to_backing, vol_to_ds). Primary lookup key is (vc, datacenter, name)."""
    ds_to_backing = {}
    vol_to_ds = {}
    raw_list = [ds for ds in (vc_datastores or ()) if isinstance(ds, dict) and ds.get("name")]
    name_counts = {}
    vc_name_counts = {}
    for ds in raw_list:
        nm = str(ds["name"])
        vc = str(ds.get("vc") or "")
        name_counts[nm] = name_counts.get(nm, 0) + 1
        if vc:
            vc_name_counts[(vc, nm)] = vc_name_counts.get((vc, nm), 0) + 1
    for ds in raw_list:
        name = str(ds["name"])
        vc = str(ds.get("vc") or "")
        dc = str(ds.get("datacenter") or ds.get("dc") or "")
        res = match_datastore(ds, ontap_volumes, ontap_luns, ontap_lifs, resolve=resolve)
        ds_to_backing[(vc, dc, name)] = res
        if name_counts.get(name, 0) == 1:
            ds_to_backing[name] = res
        if vc and vc_name_counts.get((vc, name), 0) == 1:
            ds_to_backing[(vc, name)] = res
        if res.get("matched"):
            entry = {
                "ds": name,
                "vc": vc,
                "datacenter": dc,
                "protocol": res["protocol"],
                "is_san": res["is_san"],
                "hosts": list(ds.get("hosts") or []),
                "proof": res["proof"],
            }
            vol_to_ds.setdefault((res["cluster"], res["svm"], res["volume"], res["lun"]), entry)
    return ds_to_backing, vol_to_ds


def collect_ontap_from_view(view, now=None, stale_s=600, fresh_only=True):
    """Extract live ONTAP volumes, LUNs, LIFs, aggregates, and feed status from collector view.
    When fresh_only is True (default), expired/stale ONTAP snapshots are never returned for Backed by verification."""
    sources = (view or {}).get("sources") or {}
    on_srcs = [dict(s, key=k) for k, s in sources.items() if isinstance(s, dict) and s.get("kind") == "ontap"]
    if not on_srcs:
        return None, None, None, {}, {"configured": False, "any_ok": False, "unread": [], "fresh_by_cluster": {}, "why_by_cluster": {}, "feeds": []}
    vols, luns, lifs = [], [], []
    aggr_pct = {}
    any_vols = any_luns = any_lifs = False
    unread = []
    fresh_by_cluster = {}
    why_by_cluster = {}
    feeds = []
    for src in on_srcs:
        addr = str(src.get("name") or "")
        at = src.get("at")
        age = max(0, int(float(now) - float(at))) if (now is not None and at is not None) else None
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else None
        cl = str((snap or {}).get("cluster") or addr)
        is_fresh = (src.get("state") == "ok" and bool(snap) and (now is None or (age is not None and age < float(stale_s))))
        fresh_by_cluster[cl] = "ok" if is_fresh else "stale"
        feeds.append({
            "name": addr, "kind": "ontap", "state": src.get("state") or "never",
            "fresh": "ok" if is_fresh else "stale", "asof": at, "age": age, "age_text": _fmt_age(age),
            "why": src.get("why") or "",
        })
        if src.get("state") != "ok" or not snap:
            why = src.get("why") or "not read"
            why_by_cluster[cl] = "ONTAP %s %s" % (addr, why)
            unread.append("ONTAP %s: %s" % (addr, why))
            continue
        if not is_fresh:
            why_by_cluster[cl] = "ONTAP %s data stale (%s)" % (cl, _fmt_age(age))
            if fresh_only:
                continue
        else:
            why_by_cluster[cl] = ""
        for a in snap.get("aggrs") or ():
            if not isinstance(a, dict) or not a.get("name"):
                continue
            sz, used = a.get("size"), a.get("used")
            if isinstance(sz, (int, float)) and sz > 0 and isinstance(used, (int, float)) and used >= 0:
                pct = round(100.0 * float(used) / float(sz), 1)
                aggr_pct[(cl, a["name"])] = pct
        vol_aggr = {}
        if isinstance(snap.get("volumes"), list):
            any_vols = True
            for v in snap["volumes"]:
                if isinstance(v, dict):
                    vn = str(v.get("name") or "")
                    svm = str(v.get("svm") or "")
                    ag = str(v.get("aggr") or "")
                    if svm and vn and ag:
                        vol_aggr[(svm, vn)] = ag
                    vols.append(dict(v, cluster=cl, address=addr, volume=vn))
        if isinstance(snap.get("luns"), list):
            any_luns = True
            for l_ in snap["luns"]:
                if isinstance(l_, dict):
                    ag = str(l_.get("aggr") or "") or vol_aggr.get((str(l_.get("svm") or ""), str(l_.get("volume") or "")), "")
                    luns.append(dict(l_, cluster=cl, address=addr, aggr=ag))
        if isinstance(snap.get("interfaces"), list):
            any_lifs = True
            for i in snap["interfaces"]:
                if isinstance(i, dict):
                    lifs.append(dict(i, cluster=cl, address=addr))
    return (
        vols if any_vols else None,
        luns if any_luns else None,
        lifs if any_lifs else None,
        aggr_pct,
        {
            "configured": True, "any_ok": any_vols or any_luns, "unread": unread,
            "fresh_by_cluster": fresh_by_cluster, "why_by_cluster": why_by_cluster, "feeds": feeds,
        },
    )


def _fmt_cap(b):
    if b is None or not isinstance(b, (int, float)):
        return "—"
    gb = float(b) / (1024 ** 3)
    if gb >= 1024:
        return "%.1f TB" % (gb / 1024.0)
    return "%d GB" % int(round(gb))


def _fmt_utc(ts, zone="UTC"):
    if ts is None:
        return "Not read"
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
        return dt.strftime("%H:%M:%S UTC")
    except (OSError, OverflowError, ValueError):
        return "Not read"


def _fmt_age(sec):
    if sec is None:
        return "not read"
    s = max(0, int(round(sec)))
    if s < 60:
        return "%ds ago" % s
    if s < 3600:
        return "%dm ago" % (s // 60)
    return "%dh %dm ago" % (s // 3600, (s % 3600) // 60)


def _site_of(name, pattern=""):
    try:
        rx = re.compile(str(pattern or "").strip() or r"^([A-Za-z]{4}[0-9]{2})")
    except re.error:
        rx = re.compile(r"^([A-Za-z]{4}[0-9]{2})")
    m = rx.search(str(name or ""))
    return m.group(1).upper() if m and m.groups() and m.group(1) else ""


def lun_rel(path, volume=""):
    """1.157.0: a LUN's identity inside its volume - the ONTAP path without /vol/<volume>/ (qtree/lun), so two LUNs of one
    basename in two qtrees stay two; the same rule keys the live inventory and the report-DB fallback."""
    p = str(path or "").strip().strip("/")
    vol = str(volume or "").strip("/")
    if vol and p.startswith("vol/" + vol + "/"):
        p = p[len("vol/" + vol + "/"):]
    return p


def _build_nal_indexes(nal_shown, default_aggr_max=97.0):
    """Index NetappLive.shown_model volumes and aggregates for Expand... lookup (exact cluster only)."""
    by_vol = {}
    by_lun = {}
    aggrs = {}
    aggr_max_pct = float(default_aggr_max)
    if not isinstance(nal_shown, dict):
        return by_vol, by_lun, aggrs, aggr_max_pct
    opts = ((nal_shown.get("run") or {}).get("opts") or {})
    if opts.get("aggr_max_pct") is not None:
        try:
            aggr_max_pct = float(opts["aggr_max_pct"])
        except (TypeError, ValueError):
            pass
    for a in nal_shown.get("aggrs") or ():
        if isinstance(a, dict) and a.get("a"):
            aggrs[(str(a.get("c") or ""), str(a["a"]))] = a
    for v in nal_shown.get("volumes") or ():
        if not isinstance(v, dict):
            continue
        svm = str(v.get("svm") or "")
        vol = str(v.get("v") or "")
        lun = lun_rel(v.get("lun"), vol)       # qtree/lun, same key as the live inventory
        cl = str(v.get("c") or "")
        if lun:
            by_lun[(cl, svm, vol, lun)] = v
        else:
            by_vol[(cl, svm, vol)] = v
    return by_vol, by_lun, aggrs, aggr_max_pct


def _expand_for_match(backing, nal_by_vol, nal_by_lun, nal_aggrs, live_aggr_pct, aggr_max_pct, nal_msg="", expand_meta=None, stale_why=""):
    """Compute Expand... button state for a matched or unmatched datastore."""
    if not backing or not backing.get("matched"):
        return {"enabled": False, "href": "", "why": "Not matched: %s" % ((backing or {}).get("reason") or "no NetApp match")}

    if stale_why:
        return {"enabled": False, "href": "", "why": stale_why}

    if isinstance(expand_meta, dict) and not expand_meta.get("on"):
        return {"enabled": False, "href": "", "why": expand_meta.get("why") or "Expand is disabled"}

    svm = backing["svm"]
    vol = backing["volume"]
    lun = backing.get("lun") or ""
    cl = backing.get("cluster") or ""

    nal_v = nal_by_lun.get((cl, svm, vol, lun)) if lun else nal_by_vol.get((cl, svm, vol))
    aggr = backing.get("aggr") or (str(nal_v.get("aggr") or "") if isinstance(nal_v, dict) else "")

    # Check aggregate limit from live ONTAP first, then NetApp DB run (exact cluster + aggr only)
    ag_pct = live_aggr_pct.get((cl, aggr))
    nal_ag = nal_aggrs.get((cl, aggr))
    if ag_pct is None and nal_ag is not None:
        ag_pct = nal_ag.get("pct")
    if ag_pct is None and isinstance(nal_v, dict):
        ag_pct = nal_v.get("aggr_pct")
    if ag_pct is None and nal_v is not None:
        return {"enabled": False, "href": "", "why": "Aggregate utilization unknown"}
    if ag_pct is not None and float(ag_pct) > aggr_max_pct:
        return {
            "enabled": False, "href": "",
            "why": "Aggregate %s at %.1f%% (> %g%% limit)" % (aggr, float(ag_pct), aggr_max_pct),
        }

    if nal_v is None:
        why = nal_msg or "Volume not in latest NetApp - refresh volume list run"
        return {"enabled": False, "href": "", "why": why}

    xs = nal_v.get("x") or []
    if xs and isinstance(xs[0], dict) and xs[0].get("href"):
        return {"enabled": True, "href": xs[0]["href"], "why": ""}
    return {"enabled": False, "href": "", "why": nal_v.get("off") or "Not offered for expansion"}


def build_esxi_operations(view, wall_m, nal_shown, opts, now, zone="UTC", enclave="", expand_meta=None, nal_msg=""):
    """Build the live /api/operations/esxi JSON document from live vCenter + ONTAP + NetApp DB."""
    o = opts or {}
    ds_warn = float(o.get("ds_warn", 85.0))
    ds_crit = float(o.get("ds_crit", 95.0))
    stale_s = float(o.get("stale", 600))
    site_pat = str(o.get("site_pattern") or "")

    sources = (view or {}).get("sources") or {}
    vc_srcs = sorted([dict(s, key=k) for k, s in sources.items() if isinstance(s, dict) and s.get("kind") == "vcenter"],
                     key=lambda s: str(s.get("name") or ""))

    on_vols, on_luns, on_lifs, live_aggr_pct, on_status = collect_ontap_from_view(view, now=now, stale_s=stale_s)
    nal_by_vol, nal_by_lun, nal_aggrs, aggr_max_pct = _build_nal_indexes(nal_shown, default_aggr_max=float(o.get("aggr_crit", 97.0)))

    # Index wall_m alerts/conditions/esxi outage data
    esxi_card = ((wall_m or {}).get("cards") or {}).get("esxi") or {}
    conds_by_host = {}
    for c in (wall_m or {}).get("conds") or ():
        if not isinstance(c, dict) or c.get("end") is not None:
            continue
        hn = str(c.get("host") or "").strip()
        if hn:
            conds_by_host.setdefault(hn, []).append(c)

    feeds_out = list(on_status.get("feeds") or ())
    errors = []
    hosts_out = []
    all_ds_objs = []
    vc_ages = []

    if not vc_srcs:
        errors.append(coded_error("SA-OPS-01", "vCenter credential not configured or collector not running"))

    for src in vc_srcs:
        vc_name = str(src.get("name") or "")
        at = src.get("at")
        age = max(0, int(now - float(at))) if at is not None else None
        if age is not None:
            vc_ages.append(age)
        fresh = "stale" if (src.get("state") != "ok" or not src.get("snap") or age is None or age > stale_s) else "ok"
        feeds_out.append({
            "name": vc_name, "kind": "vcenter", "state": src.get("state") or "never",
            "fresh": fresh, "asof": at, "age": age, "age_text": _fmt_age(age),
            "why": src.get("why") or "",
        })
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else None
        if src.get("state") != "ok" or not snap:
            why = src.get("why") or "collector has not answered yet"
            errors.append(coded_error("SA-OPS-01", "vCenter %s %s" % (vc_name, why)))
            # Unknown placeholder host row so missing feed stays visibly grey, never hidden/green
            hosts_out.append({
                "id": "vc:" + vc_name, "name": vc_name, "vc": vc_name, "cluster": "Not read",
                "site": _site_of(vc_name, site_pat), "ip": "", "version": "Not read",
                "sev": "unknown", "cpu": "Not read", "mem": "Not read",
                "vm_summary": "Not read", "alarm_summary": "Not read",
                "checked": _fmt_age(age), "checked_utc": _fmt_utc(at, zone),
                "worst": "Not read: vCenter %s (%s)" % (vc_name, why),
                "not_read_reason": "SA-OPS-01: %s. Cause: %s See docs/SITE_PORTAL.md#sa-ops-01" % ("vCenter not read", why),
                "datastores": [],
                "alarms": [{"sev": "unknown", "title": "vCenter telemetry not read (%s)" % vc_name,
                            "since": _fmt_utc(at, zone), "what_to_do": "Check vCenter connectivity and credentials; wait for a fresh poll."}],
            })
            continue

        raw_dss_vc = [dict(d, vc=vc_name) for d in snap.get("datastores") or () if isinstance(d, dict) and d.get("name")]
        ds_by_name = {str(d.get("name") or ""): d for d in raw_dss_vc}
        vm_by_name = {str(v.get("name") or ""): v for v in snap.get("vms") or () if isinstance(v, dict) and v.get("name")}
        if fresh == "ok":
            ds_backing, _ = match_all(raw_dss_vc, on_vols, on_luns, on_lifs)
        else:
            ds_backing = {}
        stale_ontap_whys = [w for w in (on_status.get("why_by_cluster") or {}).values() if w and "stale" in w.lower()]

        for d in raw_dss_vc:
            d_dc = str(d.get("datacenter") or d.get("dc") or "")
            all_ds_objs.append((d, ds_backing.get((vc_name, d_dc, d["name"]))))

        # Map down hosts' affected VMs from esxi_card if available
        outage_vms_by_host = {}
        for eh in esxi_card.get("hosts") or ():
            if isinstance(eh, dict) and eh.get("name"):
                outage_vms_by_host[eh["name"]] = eh

        for h in snap.get("hosts") or ():
            if not isinstance(h, dict) or not h.get("name"):
                continue
            hname = str(h["name"])
            state = str(h.get("state") or "")
            maint = bool(h.get("maint"))
            disconnected = state in ("notResponding", "disconnected")
            cpu_pct = h.get("cpu_pct")
            mem_pct = h.get("mem_pct")
            h_conds = conds_by_host.get(hname, [])
            alarms = []
            for c in h_conds:
                alarms.append({
                    "sev": "critical" if c.get("sev") == "crit" else "warning" if c.get("sev") == "warn" else "unknown",
                    "title": c.get("t") or c.get("kind") or "Wall condition",
                    "since": _fmt_utc(c.get("start"), zone),
                    "what_to_do": c.get("check") or "Inspect host in vSphere Client.",
                })
            for trg in h.get("triggered") or ():
                if isinstance(trg, (list, tuple)) and len(trg) >= 2:
                    aname, acol = trg[0] or "Triggered alarm", str(trg[1] or "")
                    if not any(aname.lower() in a["title"].lower() for a in alarms):
                        alarms.append({
                            "sev": "critical" if acol == "red" else "warning" if acol == "yellow" else "unknown",
                            "title": aname,
                            "since": _fmt_utc(at, zone),
                            "what_to_do": "Check triggered alarm '%s' on %s in vSphere Client." % (aname, hname),
                        })

            ds_rows = []
            total_vms = 0
            down_vms = 0
            ha_vms = 0
            for dname in h.get("datastores") or ():
                d = ds_by_name.get(dname)
                if not d:
                    continue
                cap, free = d.get("capacity"), d.get("free")
                used_pct = round(100.0 * float(cap - free) / float(cap), 1) if (isinstance(cap, (int, float)) and cap > 0 and isinstance(free, (int, float)) and free >= 0) else None
                acc = d.get("accessible")
                if fresh == "stale" or used_pct is None:
                    dsev = "unknown"
                elif acc is False or used_pct >= ds_crit:
                    dsev = "critical"
                elif used_pct >= ds_warn:
                    dsev = "warning"
                else:
                    dsev = "ok"

                d_dc = str(d.get("datacenter") or d.get("dc") or "")
                if fresh != "ok":
                    backing = {"matched": False, "reason": "vCenter feed stale (%s)" % _fmt_age(age)}
                else:
                    backing = ds_backing.get((vc_name, d_dc, dname)) or {"matched": False, "reason": "Not matched"}
                    if not backing.get("matched") and stale_ontap_whys and "stale" not in str(backing.get("reason") or "").lower():
                        backing = dict(backing, reason="Not verified: %s" % stale_ontap_whys[0])
                if fresh != "ok":
                    stale_why = "vCenter feed stale (%s)" % _fmt_age(age)
                elif backing.get("matched"):
                    b_cl = backing.get("cluster") or ""
                    stale_why = (on_status.get("why_by_cluster") or {}).get(b_cl) or (
                        "ONTAP feed stale" if (on_status.get("fresh_by_cluster") or {}).get(b_cl, "stale") != "ok" else ""
                    )
                else:
                    stale_why = ""
                exp = _expand_for_match(
                    backing, nal_by_vol, nal_by_lun, nal_aggrs, live_aggr_pct, aggr_max_pct,
                    nal_msg=nal_msg, expand_meta=expand_meta, stale_why=stale_why,
                )
                if backing.get("matched"):
                    ag = backing.get("aggr") or ""
                    ag_p = live_aggr_pct.get((backing.get("cluster") or "", ag))
                    if ag_p is not None:
                        backing = dict(backing, aggr_pct=ag_p)

                vm_rows = []
                for vname in d.get("vm_names") or ():
                    vm = vm_by_name.get(vname)
                    if not vm or vm.get("template") or vm.get("vcls"):
                        continue
                    total_vms += 1
                    vconn = str(vm.get("conn") or "")
                    vpow = str(vm.get("power") or "")
                    hb = str(vm.get("heartbeat") or "")
                    if fresh == "stale" or not vconn or not vpow:
                        vsev = "unknown"
                    elif vconn in ("disconnected", "inaccessible", "orphaned") or (vpow == "poweredOn" and hb == "red"):
                        vsev = "critical"
                        down_vms += 1
                    elif hb == "yellow":
                        vsev = "warning"
                    elif vconn != "connected":
                        vsev = "unknown"
                    else:
                        vsev = "ok"
                    ha_str = "HA protected" if vm.get("das_protected") else "Not HA protected"
                    if vm.get("failover"):
                        ha_str = "HA failover in progress"
                        ha_vms += 1
                    state_str = "%s · %s" % (vpow or "unknown", vconn or "unknown")
                    if hb:
                        state_str += " · HB %s" % hb
                    sizing = []
                    if vm.get("vcpu") is not None:
                        sizing.append("%s vCPU" % vm["vcpu"])
                    if vm.get("mem_mb") is not None:
                        sizing.append("%s GB" % max(1, int(round(float(vm["mem_mb"]) / 1024.0))))
                    vm_rows.append({
                        "name": vname, "sev": vsev, "state": state_str, "ha": ha_str,
                        "sizing": " · ".join(sizing) or "—",
                    })
                vm_rows.sort(key=lambda x: (SEV_RANK.get(x["sev"], 9), x["name"].casefold()))

                mount_str = (
                    ("%s:%s" % (", ".join(d.get("nas_hosts") or ()), d.get("nas_path") or ""))
                    if (d.get("nas_hosts") or d.get("nas_path"))
                    else (", ".join(d.get("vmfs_extents") or ()) or "—")
                )
                ds_rows.append({
                    "name": dname,
                    "type": d.get("type") or "—",
                    "mount_or_extent": mount_str,
                    "pct": used_pct,
                    "warn": ds_warn,
                    "crit": ds_crit,
                    "free": _fmt_cap(free),
                    "cap": _fmt_cap(cap),
                    "sev": dsev,
                    "accessible": acc,
                    "backed_by": backing,
                    "expand": exp,
                    "vms": vm_rows,
                })
            ds_rows.sort(key=lambda x: (SEV_RANK.get(x["sev"], 9), -(x["pct"] if x["pct"] is not None else -1), x["name"].casefold()))

            if fresh == "stale":
                hsev = "unknown"
            elif disconnected or any(a["sev"] == "critical" for a in alarms) or any(d["sev"] == "critical" for d in ds_rows):
                hsev = "critical"
            elif maint or any(a["sev"] == "warning" for a in alarms) or any(d["sev"] == "warning" for d in ds_rows) or (cpu_pct is not None and cpu_pct >= 90) or (mem_pct is not None and mem_pct >= 90):
                hsev = "warning"
            elif state != "connected" or h.get("maint") is None:
                hsev = "unknown"
            else:
                hsev = "ok"

            worst_parts = []
            if fresh == "stale":
                worst_parts.append("vCenter data stale (%s)" % _fmt_age(age))
            elif disconnected:
                worst_parts.append("Host %s" % state)
            elif maint:
                worst_parts.append("In maintenance mode")
            for d in ds_rows:
                if d["sev"] in ("critical", "warning"):
                    worst_parts.append("%s %.1f%%" % (d["name"], d["pct"]) if d["pct"] is not None else "%s inaccessible" % d["name"])
                    break
            if not worst_parts and alarms:
                worst_parts.append(alarms[0]["title"])
            if not worst_parts and hsev == "unknown":
                worst_parts.append("Host state not read")
            if not worst_parts:
                worst_parts.append("Connected · %s CPU · %s Mem · 0 alarms" % (
                    ("%.0f%%" % cpu_pct) if cpu_pct is not None else "—",
                    ("%.0f%%" % mem_pct) if mem_pct is not None else "—",
                ))

            eh_out = outage_vms_by_host.get(hname) or {}
            hosts_out.append({
                "id": "%s:%s" % (vc_name, hname),
                "name": hname,
                "vc": vc_name,
                "cluster": h.get("cluster") or "—",
                "site": _site_of(h.get("cluster") or hname, site_pat),
                "ip": eh_out.get("ip") or "",
                "version": h.get("version") or "ESXi",
                "sev": hsev,
                "cpu": ("%.0f%%" % cpu_pct) if cpu_pct is not None else "—",
                "mem": ("%.0f%%" % mem_pct) if mem_pct is not None else "—",
                "vm_summary": "%d (%d impacted)" % (total_vms, down_vms) if down_vms else "%d up" % total_vms,
                "alarm_summary": "%d" % len(alarms),
                "checked": _fmt_age(age),
                "checked_utc": _fmt_utc(at, zone),
                "worst": "; ".join(worst_parts),
                "datastores": ds_rows,
                "alarms": alarms,
            })

    hosts_out.sort(key=lambda x: (SEV_RANK.get(x["sev"], 9), x["name"].casefold()))

    if on_status["configured"] and not on_status["any_ok"]:
        errors.append(coded_error("SA-OPS-02", "; ".join(on_status["unread"][:2]) or "No ONTAP cluster responded"))

    # Deduplicated datastore counts for At a glance
    uniq_ds = {}
    for d, b in all_ds_objs:
        uniq_ds.setdefault((d.get("vc") or "", str(d.get("datacenter") or d.get("dc") or ""), d["name"]), (d, b))
    ds_matched = sum(1 for _, b in uniq_ds.values() if b and b.get("matched"))
    ds_crit_n = sum(1 for h in hosts_out for d in h["datastores"] if d["sev"] == "critical")
    ds_warn_n = sum(1 for h in hosts_out for d in h["datastores"] if d["sev"] == "warning")
    ds_expandable = sum(1 for h in hosts_out for d in h["datastores"] if (d.get("expand") or {}).get("enabled"))

    return {
        "now": now,
        "as_of": _fmt_utc(now, zone),
        "enclave": enclave,
        "zone": zone,
        "aggr_max_pct": aggr_max_pct,
        "ds_warn": ds_warn,
        "ds_crit": ds_crit,
        "feeds": feeds_out,
        "errors": errors,
        "summary": {
            "hosts_total": len(hosts_out),
            "hosts_ok": sum(1 for h in hosts_out if h["sev"] == "ok"),
            "hosts_crit": sum(1 for h in hosts_out if h["sev"] == "critical"),
            "hosts_warn": sum(1 for h in hosts_out if h["sev"] == "warning"),
            "hosts_unknown": sum(1 for h in hosts_out if h["sev"] == "unknown"),
            "ds_total": len(uniq_ds),
            "ds_matched": ds_matched,
            "ds_unmatched": len(uniq_ds) - ds_matched,
            "ds_crit": ds_crit_n,
            "ds_warn": ds_warn_n,
            "ds_expandable": ds_expandable,
        },
        "hosts": hosts_out,
        "expand": expand_meta or {},
    }
