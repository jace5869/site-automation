"""Read-only VI & NetApp summaries, derived solely from one viewer's finished model."""
from collections import Counter, defaultdict
import hashlib
import math
import re
from urllib.parse import quote

import ops_hide

try:
    from snapmirror_page import split_path
except ImportError:
    split_path = None

ALERT_SEV_RANK = {"P3": 1, "P2": 2, "P1": 3}
ALERT_SEV_CSS = {"P3": "info", "P2": "warn", "P1": "crit"}
ORDER = ("host_down", "ds_inaccessible", "capacity", "snapmirror", "disk", "node_ha", "host_load",
         "cluster_ha", "lun_state", "cert", "vc_services", "unmanaged", "vm_snapshot", "drift", "other")
STORAGE = {"ds_capacity": "ds", "ds_inaccessible": "ds", "aggr_capacity": "aggr",
           "vol_health": "vol", "vol_snapshot": "vol", "perf_latency": "vol", "lun_state": "vol"}
NEXT = {
    "host_down": "Check first: power state on the server's console, ping, running tasks in vCenter.",
    "cluster_ha": "Check first: who switched HA off, and is that work still going on?",
    "host_load": "Check first: DRS recommendations and the busiest VM on the host.",
    "capacity": "Check first: what grew, and old snapshots.",
    "ds_inaccessible": "Check first: can a host ping the storage address, is the volume online, does the export policy allow the hosts?",
    "lun_state": "Check first: is the LUN mapped and its volume online, and do the hosts still see their paths?",
    "disk": "Check first: spares and rebuild progress. Then open the disk case with the serial from the EMS event.",
    "node_ha": "Check first: is a giveback or a firmware update running? Switch takeover on again only when that work is done.",
    "snapmirror": "Check first: is the transfer running, failed or never scheduled?",
    "cert": "Check first: who owns the renewal. Plan it as a change: services restart and logins drop.",
    "vc_services": "Check first: services and disk space on the vCenter appliance page (port 5480).",
    "unmanaged": "Check first: is the work finished? Then manage the host again (Actions: SolarWinds).",
    "vm_snapshot": "Check first: snapshot age and owner. Deleting is the VM owner's decision, outside busy hours.",
    "drift": "Check first: which update was missed. Plan it into the next ONTAP upgrade.",
    "other": "Check first: is it still active in vCenter or on the storage cluster?",
}
RESYNC = (" Change: resync only after the storage owner confirms the copy is not in use."
          " Everything written on the copy is lost.")
IMPACT = {
    "vc_services": "Its hosts and VMs may be missing here until the services recover.",
    "unmanaged": "SolarWinds alerts nobody if this host fails.",
    "vm_snapshot": "Old snapshots slow the VM and fill the datastore.",
    "drift": "No outage. It runs another version than the other clusters.",
}
VOLUME_DOWN = ("offline", "restricted", "error")
# Only these events and alarms are the disk or connection fault itself. Anything else on the same object is its own problem.
DISK_EVENT = ("disk", "dsk", "raid", "spare")
HOST_DOWN_ALARM = ("connection", "not responding", "power state")


def chain_id(*parts):
    return ":".join(quote(str(part), safe="") for part in parts)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _short(name):
    name = str(name or "")
    return name if name.replace(".", "").isdigit() else name.split(".", 1)[0]


def _pct(value):
    return "%.0f%%" % value


def _count(number, word):
    return "%d %s%s" % (number, word, "" if number == 1 else "s")


def _site(row):
    code = row.get("site")
    return code if code and code not in ("unknown", "VI") else ""


def _impact(rows):
    # A VM can be on several stores. A managed object reference is local to its vCenter.
    seen, unread, hosts, dcs = set(), set(), set(), set()
    services = {}
    total = p1 = 0
    partial = not rows
    for row in rows:
        vc = row.get("vc") or row.get("vc_id") or ""
        hosts.update(h for h in row.get("hosts") or () if h)
        unread.update((vc, vid) for vid in row.get("unread_vm_ids") or () if vid)
        vms = row.get("vms") or ()
        count = row.get("vm_count")
        if _number(count):
            total = max(total, count)
            partial |= count > len(vms)
        elif row.get("vms") is None:
            partial = True
        for vm in vms:
            key = (vc, vm.get("id") or vm.get("name"))
            if not key[1]:
                partial = True
                continue
            if key in seen:
                continue
            seen.add(key)
            if vm.get("ad_dc") and vm.get("name"):
                dcs.add(vm["name"])
            pri = vm.get("pri")
            p1 += pri == "P1"
            # Secondary memberships must not count the same VM twice within a service.
            names = set()
            for item in [dict(name=vm.get("svc"), pri=pri), *(vm.get("memberships") or ())]:
                name = item.get("name")
                if not name:
                    continue
                svc = services.setdefault(name, {"name": name, "pri": "P3", "vms": 0})
                if ALERT_SEV_RANK.get(item.get("pri"), 0) > ALERT_SEV_RANK[svc["pri"]]:
                    svc["pri"] = item["pri"]
                svc["vms"] += name not in names
                names.add(name)
    partial |= bool(unread - seen)
    total = max(total, len(seen | unread))
    ranked = sorted(services.values(), key=lambda s: (-ALERT_SEV_RANK[s["pri"]], -s["vms"], s["name"]))
    return {"services": ranked, "vms": total if total or not partial else None, "p1_vms": p1 if not partial else None,
            "hosts": sorted(hosts), "ad_dcs": sorted(dcs),
            "p1_services": sum(s["pri"] == "P1" for s in ranked), "p2_services": sum(s["pri"] == "P2" for s in ranked),
            "text": ("VM impact unknown" if not total and partial else
                     "At least %d VMs · inventory incomplete" % total if partial else "%d VMs (%d P1)" % (total, p1))}


class _Inventory:
    """Index visible objects by their real keys. Never join on short names or alert text."""

    def __init__(self, model):
        na = model.get("netapp") or {}
        self.vcs = {v["id"]: v for v in model.get("vcenters") or () if v.get("id")}
        self.hosts = {h["id"]: h for vc in self.vcs.values() for cl in vc.get("clusters") or ()
                      for h in cl.get("hosts") or () if h.get("id")}
        self.host_clusters = {h["id"]: cl.get("id") for vc in self.vcs.values() for cl in vc.get("clusters") or ()
                              for h in cl.get("hosts") or () if h.get("id")}
        self.ds = {d["id"]: d for d in model.get("datastores") or () if d.get("id")}
        self.vol = {v["id"]: v for v in na.get("volumes") or () if v.get("id")}
        self.aggr = {a["id"]: a for a in na.get("aggregates") or () if a.get("id")}
        self.nodes = {chain_id(n.get("cluster"), n.get("node")): n for n in na.get("nodes") or ()}
        self.disks = {chain_id(n.get("cluster"), n.get("node")): n for n in (na.get("disks") or {}).get("rows") or ()}
        self.vols_by_aggr = defaultdict(list)
        self.ds_by_vol = defaultdict(list)
        self.ds_by_aggr = defaultdict(list)
        self.aggrs_by_node = defaultdict(list)
        for a in self.aggr.values():
            self.aggrs_by_node[chain_id(a.get("cluster"), a.get("node"))].append(a)
        for v in self.vol.values():
            for aid in self.parents(v):
                self.vols_by_aggr[aid].append(v)
        for d in self.ds.values():
            if d.get("vol_id"):
                self.ds_by_vol[d["vol_id"]].append(d)
            for aid in self.parents(d):
                self.ds_by_aggr[aid].append(d)

        clusters = (model.get("vmware") or {}).get("clusters") or ()
        self.clusters = {(c.get("vc"), c.get("datacenter"), c.get("name")): c for c in clusters}
        self.cluster_ids = {c["id"]: c for c in clusters if c.get("id")}
        self.versions = {v.get("cluster"): v for v in na.get("versions") or ()}
        self.min_spares = (na.get("disks") or {}).get("min_spares")
        self.mirrors, self.sources = {}, {}
        for sm in na.get("snapmirror") or ():
            oid = (sm.get("dst_cluster") or sm.get("cluster") or "").casefold() + "|" + (sm.get("dst") or "")
            self.mirrors[oid] = sm
            src, dst = self.endpoint(sm, "src"), self.endpoint(sm, "dst")
            if src and dst and src != dst:
                self.sources[dst] = src

    def endpoint(self, sm, side):
        if split_path:
            cluster, svm, vol = split_path(sm.get(side))
            cluster = sm.get(side + "_cluster") or cluster
            if cluster and svm and vol:
                vid = chain_id(cluster, svm, vol)
                if vid in self.vol:
                    return vid
        return None

    def down(self, vid):
        return ((self.vol.get(vid) or {}).get("state") or "").lower() in VOLUME_DOWN

    def parents(self, obj):
        volume = self.vol.get(obj.get("vol_id")) or obj
        ids = volume.get("aggr_ids") or [volume.get("aggr_id") or obj.get("aggr_id")]
        return sorted({aid for aid in ids if aid in self.aggr})

    def capacity_root(self, typ, oid, obj, active):
        """One root even for a FlexGroup with several alerting constituents."""
        vid = oid if typ == "vol" else obj.get("vol_id")
        rank = max(active.get(("chain", vid), 0), active.get((typ, oid), 0))

        def parent(item):
            # A parent never hides a worse problem under its own, milder title.
            return next((p for p in self.parents(item) if active.get(("aggr", p), 0) >= rank), None)

        aid = parent(obj)
        if aid:
            return "aggr", aid, self.aggr[aid], None
        if vid not in self.vol or ("vol", vid) not in active:
            return typ, oid, obj, None
        # A suffix alone cannot establish that this is a copy. Avoid following
        # cascades or cycles when the immediate source is itself a destination.
        volume = self.vol[vid]
        src = self.sources.get(vid)
        if src and src not in self.sources:
            aid = parent(self.vol[src])
            if aid or active.get(("vol", src), 0) >= rank:
                copy = dict(kind="dr_copy", name=volume.get("name"), site=_site(volume),
                            pct=volume.get("pct"), text="Copy · " + (volume.get("name") or vid))
                if aid:
                    return "aggr", aid, self.aggr[aid], copy
                return "vol", src, self.vol[src], copy
        return "vol", vid, volume, None

    def storage(self, kind, oid):
        if kind == "aggr":
            return self.aggr[oid], self.vols_by_aggr[oid], self.ds_by_aggr[oid]
        obj = self.ds[oid] if kind == "ds" else self.vol[oid]
        volume = self.vol.get(obj.get("vol_id")) if kind == "ds" else obj
        parents = self.parents(obj)
        aid = obj.get("chain_aggr_id") or obj.get("aggr_id")
        aggr = self.aggr.get(aid if aid in parents else next(iter(parents), None))
        return aggr or {}, [volume] if volume else [], [obj] if kind == "ds" else self.ds_by_vol[oid]


def _storage_detail(row, own, inv, allowed):
    ag, volumes, stores = inv.storage(row["obj_kind"], row["obj_id"])
    imp = _impact(stores)
    row["impact"] = imp
    row["chain"] = {
        "site": row["site"], "aggr": ag.get("name", ""), "aggr_id": ag.get("id", ""), "aggr_pct": ag.get("pct"),
        "vols": [{"name": v.get("name"), "cluster": v.get("cluster"), "svm": v.get("svm"), "pct": v.get("pct"), "snap_pct": v.get("snap_pct")} for v in volumes],
        "dss": [{"name": d.get("name"), "pct": d.get("used_pct"), "vms": d.get("vm_count"),
                 "p1": d.get("p1_count")} for d in stores], "hosts": imp["hosts"],
    }
    if row["kind"] != "capacity":
        if volumes and row["kind"] == "ds_inaccessible" and inv.down(volumes[0].get("id")):
            row["next"] = "Check first: who took %s %s, and why. Bringing it back is a change for the storage owner." % (
                volumes[0]["name"], volumes[0]["state"].lower())
        return
    slow = next((a for a in own if a.get("condition") == "perf_latency"), None)
    if slow and " latency " in (slow.get("title") or "") and len(own) > 1:
        imp["text"] += " · already slow, " + slow["title"].rsplit(" latency ", 1)[1]
    if not stores:
        imp["text"] = "No datastore known on it" + (imp["text"].partition("VM impact unknown")[2])
    if volumes and "snapshots" in allowed:
        row["links"].append("snapshots")
    # A FlexGroup may also have a blocked constituent outside the displayed chain.
    blocked = next((inv.aggr[p] for v in volumes for p in inv.parents(v) if inv.aggr[p].get("expand_blocked")), None)
    blocked = blocked or (ag if ag.get("expand_blocked") else None)
    blocked = blocked or next((v for v in volumes if v.get("expand_blocked")), None)
    snaps = next((v for v in volumes if not v.get("snap_hx", {}).get("quiet")
                  and (v.get("snap_overflow") or v.get("snap_sev") in ("warn", "crit"))), None)
    steps = "Check first: old snapshots on %s." % snaps["name"] if snaps else NEXT["capacity"]
    if blocked:
        limit = blocked.get("expand_max_pct")
        steps += " Expand is blocked" + (" above %g%%." % limit if _number(limit) else ".")
        room = [a for a in inv.aggr.values() if a.get("cluster") == blocked.get("cluster") and a is not blocked
                and _number(a.get("pct")) and _number(a.get("warn")) and a["pct"] < a["warn"] - 10 and not a.get("stale")]
        if room:
            best = min(room, key=lambda a: (a["pct"], a["id"]))
            steps += " Change, with the storage owner: move a volume to %s (%s full)." % (best["name"], _pct(best["pct"]))
    elif row["obj_kind"] != "aggr" and volumes and _number(ag.get("pct")):
        steps += " %s behind it is %s full." % (ag["name"], _pct(ag["pct"]))
    if not blocked and volumes and "expand" in allowed and not row.get("not_read"):
        row["links"].append("expand")
    row["next"] = steps


def _storage_title(row, obj, own):
    name, kind = row["obj_name"], row["obj_kind"]
    used = obj.get("used_pct") if kind == "ds" else obj.get("pct")
    raw = (own[0].get("title") or "").removesuffix(" (CRIT)")
    if own[0].get("condition") == "vol_snapshot":
        return raw
    if row["kind"] == "lun_state":
        return "LUN on %s: %s" % (name, raw.rsplit(" LUN ", 1)[1].lower()) if " LUN " in raw else raw
    if row["kind"] == "ds_inaccessible":
        return "%s is %s" % (name, obj["state"].lower()) if kind == "vol" else "%s cannot be reached" % name
    if all(a.get("condition") == "perf_latency" for a in own):
        return "%s is slow: %s" % (name, raw.rsplit(" latency ", 1)[1]) if " latency " in raw else raw
    if not _number(used):
        return raw
    # Below the limit something else is wrong with the volume. Say that, not a harmless fill level.
    if kind == "vol" and obj.get("reason") and _number(obj.get("warn")) and used < obj["warn"]:
        return "%s: %s" % (name, obj["reason"][:1].lower() + obj["reason"][1:])
    days = obj.get("days")
    soon = " · full in " + obj["days_text"] if _number(days) and 0 < days <= 30 and obj.get("days_text") else ""
    return "%s is %s full%s" % (name, _pct(used), soon)


def _mirror_words(row, obj):
    volume = (obj.get("src") or "").rsplit(":", 1)[-1] or "a volume"
    to = obj.get("dst_site") or _short(obj.get("dst_cluster") or obj.get("cluster"))
    copy = "Copy of %s%s" % (volume, " to " + to if to else "")
    lag, limit = obj.get("lag_min"), obj.get("limit_min")
    if (obj.get("state") or "").lower().replace("_", "-") == "broken-off":
        row["title"] = copy + " is broken off"
        row["next"] = "Check first: who broke it, and is the copy in use (DR test, failover)?" + RESYNC
    else:
        if _number(lag) and _number(limit) and lag > limit:
            row["title"] = "%s is %s behind (limit %s)" % (copy, obj.get("lag_text"), obj.get("limit_text"))
        else:
            row["title"] = "%s: %s" % (copy, (obj.get("health_label") or "needs a look").lower())
        row["next"] = NEXT["snapmirror"]


def _node_words(row, obj, aggrs):
    name, names = row["obj_name"], ", ".join(a.get("name") or "" for a in aggrs)
    if row["kind"] == "disk":
        failed, spares = obj.get("failed"), obj.get("spares")
        left = _count(spares, "spare") + " left" if _number(spares) else "spares not read"
        row["title"] = ("%s has %s, %s" % (name, _count(failed, "failed disk"), left) if _number(failed) and failed
                        else "%s: %s" % (name, left))
        text = "Another failed disk puts %s at more risk" % (names or "its data")
    else:
        partner = obj.get("partner") if obj.get("partner") not in (None, "", "—") else "the partner"
        if obj.get("takeover_ok") is False and obj.get("sev") != "crit":
            row["title"] = "%s cannot take over for its partner" % name
            text = "If %s fails, its volumes go offline instead of moving here" % partner
        else:
            row["title"] = "%s is %s" % (name, (obj.get("state") or "not healthy").lower())
            text = "Its volumes run on %s or are offline" % partner
    vms = row["impact"]["vms"]
    row["impact"]["text"] = text + (" (%s)." % _count(vms, "VM") if vms else ".")


def _host_words(row, obj, own, inv):
    name, kind = row["obj_name"], row["kind"]
    imp = row["impact"] = _impact([obj])
    vms = _count(imp["vms"], "VM") + (" (%d P1)" % imp["p1_vms"] if imp["p1_vms"] else "") if imp["vms"] is not None else ""
    if kind == "host_down":
        row["chain"].update(down_since=obj.get("down_since"), down_age=obj.get("down_age") or "")
        row["title"] = "%s is down" % name
        imp["text"] = vms + " on it at the last read" if vms else imp["text"]
        if imp["ad_dcs"]:
            imp["text"] += " · domain controller " + ", ".join(_short(d) for d in imp["ad_dcs"])
        if (inv.clusters.get((obj.get("vc"), obj.get("datacenter"), obj.get("cluster"))) or {}).get("n_plus_one") is False:
            imp["text"] += " · no spare host left in " + obj["cluster"]
    else:
        load = next((a.get("title") or "" for a in own if a.get("condition") == "host_load"), "")
        load = load.removeprefix(name).strip()
        if load:
            row["title"] = "%s is busy: %s" % (name, load.replace("MEM", "memory").replace("Latency", "latency").replace(" / ", " · "))
        imp["text"] = vms + " may be slow" if vms else imp["text"]


def _describe(row, obj, own, inv, allowed):
    kind, name = row["kind"], row["obj_name"]
    chain = row["chain"]
    unread = any(a.get("condition") == "unreachable" for a in own)
    if own[0].get("condition") == "vol_snapshot" and row["obj_kind"] == "vol":
        chain.update(site=row["site"], vols=[{k: obj.get(k) for k in ("name", "cluster", "svm", "pct", "snap_pct")}])
        row["title"] = _storage_title(row, obj, own)
        row["next"] = "Check first: old snapshots on %s." % name
        row["impact"] = {"text": "Snapshots can use space reserved for volume data."}
        if "snapshots" in allowed:
            row["links"].append("snapshots")
    elif row["obj_kind"] in ("vol", "aggr", "ds"):
        _storage_detail(row, own, inv, allowed)
        row["title"] = _storage_title(row, obj, own)
    elif row["obj_kind"] == "host":
        chain.update(host=name, cluster=obj.get("cluster", ""), site=row["site"])
        if kind in ("host_load", "host_down"):
            _host_words(row, obj, own, inv)
            if "act_host" in allowed:
                row["links"].append("act_host")
    elif kind == "cluster_ha":
        chain.update(cluster=name, site=row["site"])
        faults = {a.get("condition") for a in own}
        row["title"] = "%s: %s" % (name, " and ".join(filter(None, ("HA is off" if "cluster_ha" in faults else "",
                                                                    "no spare host" if "cluster_n1" in faults else ""))))
        if "cluster_ha" not in faults:
            row["next"] = "Check first: which host is out of the cluster, and which VMs grew."
        if "cluster_ha" in faults and (obj or {}).get("hosts_down"):
            row["impact"] = {"text": "A host is down: its VMs do not start on the other hosts by themselves."}
        else:
            row["impact"] = {"text": "If a host fails, its VMs stay off until someone starts them."
                             if "cluster_ha" in faults else "If a host fails, the others have no room for all its VMs."}
    elif row["obj_kind"] == "vcenter":
        chain.update(vcenter=name, site=row["site"])
        if kind == "vc_services" and not unread:
            row["title"] = "%s: some vCenter services have problems" % name
    elif kind == "snapmirror":
        chain.update({k: obj.get(k) or "" for k in ("src", "dst", "src_site", "dst_site", "lag_text", "limit_text", "state")})
        stores = inv.ds_by_vol.get(inv.endpoint(obj, "src"), [])
        chain["dss"] = [d.get("name") for d in stores]
        _mirror_words(row, obj)
        imp = row["impact"] = _impact(stores)
        imp["text"] = imp["text"] + " without an up-to-date copy" if stores and imp["vms"] else (
            "The copy cannot be relied on until this is fixed.")
        row["where"] = " to ".join(filter(None, (obj.get("src_site"), obj.get("dst_site")))) or row["where"]
        if "snapmirror" in allowed:
            row["links"].append("snapmirror")
    elif kind in ("disk", "node_ha"):
        aggrs = inv.aggrs_by_node[row["obj_id"]]
        chain.update(node=name, site=row["site"], aggrs=[a.get("name") for a in aggrs])
        if kind == "node_ha":
            chain["partner"] = obj.get("partner") or ""
        row["impact"] = _impact([d for a in aggrs for d in inv.ds_by_aggr[a["id"]]])
        _node_words(row, obj, aggrs)
    elif kind == "drift":
        row["title"] = "%s runs another ONTAP version%s" % (name, " (%s)" % obj["version"].removeprefix("NetApp Release ")
                                                                if obj.get("version") else "")
    if unread:
        row["title"] = "%s cannot be read" % _short(name.removeprefix("ONTAP "))
        row["next"] = "Check first: does it answer in the browser, and is the portal's account expired or locked?"
        row["not_read"] = True
        row["impact"] = {"text": "Everything on it is unknown here, not OK."}
    elif kind == "cert":
        days = obj.get("cert_days")
        if _number(days):
            row["age"] = "expired" if days < 0 else "ends in %d d" % days
            row["title"] = "%s certificate %s" % (name, "has expired" if days < 0 else "ends in " + _count(days, "day"))
        row["impact"] = {"text": "When it ends, vCenter can lose this host. VMs keep running." if row["obj_kind"] == "host"
                         else "When it ends, logins and these readings can stop. VMs keep running."}
    elif kind == "unmanaged":
        row["title"] = "%s is unmanaged in SolarWinds%s" % (name, " for " + row["age"] if row["age"][:1].isdigit() else "")
    elif kind == "vm_snapshot":
        snaps = obj.get("snaps") or {}
        if _number(snaps.get("oldest_days")) and _number(snaps.get("size_gb")):
            row["title"] = "Old VM snapshots on %s: %s, %.0f GB" % (name, _count(snaps["oldest_days"], "day"), snaps["size_gb"])
    elif kind == "other":
        if any(a.get("condition") == "maint" for a in own):
            row["next"] = "Check first: is the work still going on? If not, take the host out of maintenance."
        row["impact"] = {"text": (own[0].get("desc") or "No more details in the last read.")[:160]}
    row["impact"] = {"services": [], "vms": None, "p1_vms": None, "ad_dcs": [], "hosts": [],
                     "text": IMPACT.get(kind, "VM impact unknown"), **row["impact"]}
    if row.get("not_read") and not unread:
        row["title"] = "Not read · " + row["title"]
    row["title"] = row["title"] or name or "Alert"
    row["short"] = row["title"].split(" · full in ")[0][:72]
    if "ask_act" in allowed:
        row["links"].append("ask_act")


def problem_members(model, alerts, conditional, hide, inventory):
    """Match original causes before filtering. Keep each underlying alert's real owner."""
    owners = {}
    luns = {l["id"] for v in model["netapp"]["volumes"] for l in v["lun_rows"]}
    for a in alerts:
        cond, oid = a["condition"], a["object_id"]
        if cond not in STORAGE:
            continue
        key = ("snap" if cond == "vol_snapshot" else STORAGE[cond], a.get("volume_id") or oid)
        if cond == "lun_state" or a.get("lun_id") in luns:
            key = ("lun", oid)
        owners[a["id"]] = (key, conditional.get(oid) if cond == "vol_health" else None)
    for row in page_causes(model, alerts, original=hide.original):
        if row["hide_policy"]["hide"] == "never":
            if row.get("not_read") or row["obj_kind"] == "ds":
                hide.protected.update(row["alerts"])
            continue
        target = row["hide_target"]
        key = target["kind"], target["id"]
        hide.problems.append([owners.get(aid, (key, None)) for aid in row["alerts"]])
        if key in inventory:
            obj = inventory[key]
            if key[0] == "host":
                obj["sev"] = "crit" if row["pri"] == "P1" or obj["sev"] == "crit" else "warn"
            if row["pri"] == "P1":
                obj.setdefault("findings", {})[row["key"]] = hide.original[row["key"]]
            if key[0] in ("host", "vm", "copy"):
                hide.alert_targets.update(dict.fromkeys(row["alerts"], key))


def _family(name, sep, parts):
    words = name.split(sep)
    if len(words) > 1:
        return sep.join(words[:min(parts, len(words) - 1)]) + sep
    return re.sub(r"[0-9]+$", "", name)


def _action(row, obj, own, inv):
    kind, typ, oid = row["kind"], row["obj_kind"], row["obj_id"]
    target = typ if typ in ("ds", "aggr", "vol") else ""
    if kind == "snapmirror" and typ:
        target = "copy"
    elif typ == "host" and kind in ("host_load", "cert", "unmanaged"):
        target = "host"
    elif own[0].get("vm_ref"):
        target, oid = "vm", own[0]["vm_ref"]
    elif typ == "vol" and own[0].get("condition") == "vol_snapshot":
        target = "snap"
    rule = ops_hide.policy(kind, obj, bool(target), row.get("not_read"))
    row["hide_policy"] = rule.copy()
    if rule["hide"] != "never":
        row["hide_target"] = dict(kind=target, id=oid)
    pct = obj.get({"snap": "snap_pct", "ds": "used_pct"}.get(target, "pct"))
    group = like = None
    site = row["site"] or "No center"
    detail, name = row["title"], row["obj_name"]
    if target == "copy" and rule["hide"] == "yes":
        scope, value = ops_hide.copy_scope(obj)
        if value:
            title = ("load-sharing copies of " + value if scope == "ls" else "copies from " + value.replace(">", " to "))
            group = (scope, value, title)
            like = (scope, value, title[0].upper() + title[1:])
            detail = obj.get("lag_text") or detail
            name = name.rsplit(":", 1)[-1]
    elif target == "host":
        cluster = inv.host_clusters.get(oid)
        if cluster:
            like = ("hostcl", cluster, "Hosts in " + obj.get("cluster", ""))
            if kind == "host_load":
                group = ("load", cluster, "hosts busy in " + obj.get("cluster", ""))
                detail = detail.partition(": ")[2] or detail
        if kind == "cert":
            group = ("cert", site, "host certificates ending in " + site)
            detail = row["age"]
    elif target == "snap":
        group = ("snap", site, "volumes with snapshot problems in " + site)
        if obj.get("svm"):
            like = ("snapsvm", obj["svm"], "Snapshot findings on " + obj["svm"])
    elif target in ("ds", "vol", "vm"):
        if target == "vm":
            name = own[0]["vm_name"]
            prefix = re.sub(r"[0-9]+$", "", name)
        else:
            prefix = _family(name, "_", 3) if target == "vol" else _family(name, "-", 2)
        if prefix and prefix != name:
            label = {"ds": "Datastores", "vol": "Volumes", "vm": "VMs"}[target]
            like = ("prefix", prefix, label + " starting with " + prefix)
        if target == "vol" and kind == "capacity" and row["pri"] == "P1":
            group = ("volcap", site, "volumes nearly full in " + site)
    if kind == "vm_snapshot":
        group = ("vmsnap", site, "old VM snapshot findings in " + site)
    if _number(pct):
        detail = "%g%%" % pct
    else:
        pct = None
    member = dict(key=row["key"], name=name, detail=detail, since=row["since"])
    return group, like if rule["hide"] == "yes" else None, member, pct


def page_causes(model, alerts, hide=None, original=None):
    inv = _Inventory(model)
    if hide:
        # Storage can be absent from the table while its outage still needs a row.
        for a in alerts:
            if a.get("condition") == "vol_health":
                oid = a["object_id"]
                vol = hide.inventory.get(("vol", oid))
                if vol and vol.get("state") in VOLUME_DOWN:
                    inv.vol.setdefault(oid, vol)
            elif a.get("condition") == "ds_inaccessible":
                oid = a["object_id"]
                if oid not in inv.ds and ("ds", oid) in hide.inventory:
                    inv.ds[oid] = hide.inventory["ds", oid]
    allowed = (model.get("me") or {}).get("links") or ()
    objects = {"vol": inv.vol, "aggr": inv.aggr, "ds": inv.ds}
    active = {}

    def mark(key, rank):
        active[key] = max(active.get(key, 0), rank)

    for a in alerts:
        typ, oid = STORAGE.get(a.get("condition")), a.get("volume_id") or a.get("object_id")
        rank = ALERT_SEV_RANK[a["pri"]]
        if a.get("condition") in ("aggr_capacity", "vol_health", "perf_latency"):
            mark((typ, oid), rank)
        if typ == "vol" and a.get("condition") not in ("lun_state", "vol_snapshot") and not inv.down(oid):
            mark(("chain", oid), rank)
        elif a.get("condition") == "ds_capacity" and oid in inv.ds:
            mark(("ds", oid), rank)
            mark(("chain", inv.ds[oid].get("vol_id")), rank)
    active.pop(("chain", None), None)
    disks = {a.get("object_id") for a in alerts if a.get("condition") == "disk_health"}
    host_faults = {(a.get("object_id"), a.get("condition")) for a in alerts}

    def own_alarm(hid, cond):
        cond = cond.lower()
        if (hid, "host_down") in host_faults and any(word in cond for word in HOST_DOWN_ALARM):
            return "host_down"
        load = any(word in cond for word in ("cpu", "memory"))
        return "host_load" if load and (hid, "host_load") in host_faults else None

    groups = {}
    # Prefer the chain root among equally severe alerts. Names and changing metrics
    # never determine identity or which member leads the cause.
    lead_order = {"aggr_capacity": 0, "disk_health": 0, "host_down": 0, "host_load": 0, "vol_health": 1}
    for a in sorted(alerts, key=lambda a: (-ALERT_SEV_RANK[a["pri"]], lead_order.get(a.get("condition"), 2),
                                           a.get("id") or "")):
        aid = a.get("id") or a.get("key") or ""
        cond = a.get("condition") or ""
        oid = a.get("object_id") or ""
        kind, typ, obj = "other", "", {}
        member = related = None
        if cond in STORAGE:
            typ = STORAGE[cond]
            kind = cond if cond in ("ds_inaccessible", "lun_state") else "capacity"
            if cond == "lun_state" and oid not in inv.vol:
                oid = oid.rsplit(":", 1)[0]
            oid = a.get("volume_id") or oid
            obj = objects[typ].get(oid)
            if obj:
                member = dict(kind=typ, id=oid, name=obj.get("name"), cond=cond, title=a.get("title"))
                if cond == "vol_health" and inv.down(oid):
                    kind = "ds_inaccessible"
                elif kind == "capacity" and typ != "aggr" and cond != "vol_snapshot":
                    typ, oid, obj, related = inv.capacity_root(typ, oid, obj, active)
        elif cond in ("disk_health", "ems", "node_health"):
            event = ""
            if cond == "ems":
                oid, _, event = oid.rpartition(":")
            if cond == "node_health":
                kind, typ, obj = "node_ha", "node", inv.nodes.get(oid)
            elif oid in disks and (cond == "disk_health" or
                                   any(part.startswith(DISK_EVENT) for part in event.lower().split("."))):
                kind, typ, obj = "disk", "node", inv.disks.get(oid)
        elif cond == "snapmirror":
            kind, typ, obj = "snapmirror", "snapmirror", inv.mirrors.get(oid)
            if obj:
                oid = obj.get("id") or oid
        elif cond.startswith("host_alarm:") and own_alarm(oid, cond):
            # vCenter's own alarm for the same fault is the same problem, not a second one.
            kind, typ, obj = own_alarm(oid, cond), "host", inv.hosts.get(oid)
            if obj:
                member = dict(kind="host", id=oid, name=obj.get("short"), cond="host_alarm", title=a.get("title"))
        elif cond in ("host_down", "host_load", "unmanaged", "snapshots", "maint") or (
                cond == "cert_expiry" and a.get("source") == "host"):
            kind = {"snapshots": "vm_snapshot", "cert_expiry": "cert", "maint": "other"}.get(cond, cond)
            typ, obj = "host", inv.hosts.get(oid)
        elif cond in ("cluster_ha", "cluster_n1"):
            kind, typ, obj = "cluster_ha", "vmcluster", inv.cluster_ids.get(oid)
        elif cond in ("cert_expiry", "services") or (cond == "unreachable" and a.get("source") == "vcenter"):
            kind = "cert" if cond == "cert_expiry" else "vc_services"
            typ, obj = "vcenter", inv.vcs.get(oid)
        elif cond == "version_drift":
            kind, typ, obj = "drift", "cluster", inv.versions.get(oid)
        if not obj:
            typ, oid = "", a.get("object_id") or aid
            obj = {"name": a.get("asset"), "site": a.get("site")}
        key = "%s:%s:%s" % (kind, typ, oid) if typ else "alert:" + aid
        if cond == "vol_snapshot":
            key = "snap:" + key
        elif cond == "snapshots":
            key = "vm_snapshot:" + aid
        if key not in groups:
            name = (obj.get("short") or obj.get("name") or obj.get("node") or obj.get("dst")
                    or (obj.get("cluster") if kind == "drift" else "") or a.get("asset") or "")
            site = _site(obj if "site" in obj else a)
            where = " · ".join(filter(None, (site or "No center", _short(obj.get("vc")),
                                             obj.get("cluster") if obj.get("cluster") != name else "")))
            cid = hashlib.sha256(key.encode()).hexdigest()[:24]
            groups[key] = (obj, [], {
                "id": cid, "key": kind + ":" + cid, "ask_key": "ca-" + cid[:16],
                "kind": kind, "pri": a["pri"], "sev": ALERT_SEV_CSS[a["pri"]], "site": site,
                "obj_kind": typ, "obj_id": oid, "obj_name": name, "alerts": [], "members": [], "related": [],
                "title": a.get("title") or name or "Alert", "where": where, "age": a.get("age") or "",
                "since": None, "chain": {}, "impact": {}, "links": [], "next": NEXT[kind],
            })
        row = groups[key][2]
        groups[key][1].append(a)
        row["alerts"].append(aid)
        if a.get("not_read") or a.get("stale") or obj.get("stale"):
            row["not_read"] = True
        if _number(a.get("since")) and (row["since"] is None or a["since"] < row["since"]):
            row["since"] = a["since"]
        if member and (len(row["alerts"]) > 1 or member["id"] != oid):
            row["members"].append(member)
        if related and related not in row["related"]:
            row["related"].append(related)
    result = []
    actions = {}
    for obj, own, row in groups.values():
        _describe(row, obj, own, inv, allowed)
        actions[row["key"]] = _action(row, obj, own, inv)
        result.append(row)
    result.sort(key=lambda r: (-ALERT_SEV_RANK[r["pri"]], ORDER.index(r["kind"]), r["site"] or "~", r["title"], r["id"]))
    families, sisters = defaultdict(list), defaultdict(list)
    for row in result:
        family, like, member, pct = actions[row["key"]]
        if family:
            families[family, row["pri"], bool(row.get("not_read"))].append(row)
        if like:
            sisters[row["kind"], row["hide_target"]["kind"], like].append(row)
        baseline = dict(level=row["pri"], pct=pct, members=1)
        if original is not None:
            original[row["key"]] = baseline
        if hide:
            sources = {source for aid in row["alerts"] for source in hide.alert_sources.get(aid, ())}
            hide.causes[row["key"]] = dict(policy=row["hide_policy"], target=row.get("hide_target"), title=row["title"],
                                           baseline=baseline, sources=sorted(sources))
    for ((scope, value, title), pri, unread), rows in families.items():
        if len(rows) < 2:
            continue
        # Send the member table once, even for hundreds of hosts in one cluster.
        for row in rows:
            row["group"] = dict(key="|".join((scope, value, pri, "unread" if unread else "read")),
                                title="%d %s" % (len(rows), title))
            if original is not None:
                original[row["key"]]["members"] = len(rows)
            if hide:
                hide.causes[row["key"]]["baseline"]["members"] = len(rows)
        members = [actions[row["key"]][2] for row in rows]
        rows[0]["group"].update(names=[m["name"] for m in members], members=members)
    for (_, what, (scope, value, label)), rows in sisters.items():
        if len(rows) >= 2:
            for row in rows:
                row["like_this"] = dict(count=len(rows), label=label, scope=scope, what=what, value=value)
    if hide:
        hide.acknowledge(result)
        for row in result:
            if row.get("ack") and "group" in row:
                actions[row["key"]][2]["ack"] = row["ack"]
    return result


def tv_rows(rows):
    """The five TV slots and the overflow counts use the same open causes."""
    important = ("host_down", "ds_inaccessible", "snapmirror", "disk", "node_ha")
    keys = []
    more = dict(p1=0, p2=0, p3=0)
    for row in rows:
        if row.get("ack"):
            continue
        if len(keys) < 5 and (row["pri"] == "P1" or row["kind"] in important
                              or (row["kind"] == "capacity" and row["obj_kind"] == "aggr")):
            keys.append(row["key"])
        else:
            more[row["pri"].lower()] += 1
    return dict(keys=keys, more=more)


def _fresh(feed):
    return (feed.get("state") == "ok" and feed.get("fresh") == "ok" and feed.get("read", True)
            and _number(feed.get("age_s")) and feed["age_s"] >= 0)


def _oldest(feeds):
    return max(feeds, key=lambda f: f["age_s"] if _number(f.get("age_s")) else math.inf, default={})


def _read(model):
    na = model.get("netapp") or {}
    feeds = list(model.get("feeds") or ())
    # The first failed database read has no run and hence no entry in feeds yet.
    if na.get("db_old") and not any(f.get("kind") == "ontap_db" for f in feeds):
        feeds.append({"kind": "ontap_db", "name": "ONTAP DB", "why": na.get("db_stale_why")})
    failed = [{"name": f.get("name") or f.get("kind") or "Feed", "age_text": f.get("age_text") or "Not read",
               "why": f.get("why") or ("Late" if f.get("fresh") == "late" else "Not read or stale")}
              for f in feeds if not _fresh(f)]
    return {"ok": len(feeds) - len(failed), "total": len(feeds), "not_read": failed,
            "oldest_text": _oldest(feeds).get("age_text") or "", "as_of": model.get("as_of") or ""}


def _unknown(model):
    """What was not read although its feed is fresh, in words."""
    na, vm = model.get("netapp") or {}, model.get("vmware") or {}
    hosts = [h for v in model.get("vcenters") or () for cl in v.get("clusters") or () for h in cl.get("hosts") or ()]
    disks = na.get("disks") or {}
    with_disks = {(d.get("cluster"), d.get("node")) for d in disks.get("rows") or ()}
    nodes = na.get("nodes") or ()

    def dark(rows):
        return sum((r.get("sev") or "unknown") == "unknown" for r in rows or ())

    rows = (
        (sum((h.get("state") or "unknown") == "unknown" for h in hosts), "%d host%s"),
        (sum((c.get("hosts_total") or 0) > 1 and (c.get("ha") is None or c.get("n_plus_one") is None)
             for c in vm.get("clusters") or ()), "HA or spare room of %d cluster%s"),
        (sum(max(c.get("cpu_unread") or 0, c.get("mem_unread") or 0) > (c.get("hosts_unknown") or 0)
             for c in vm.get("clusters") or ()), "host load of %d cluster%s"),
        (dark(model.get("datastores")), "%d datastore%s"),
        (dark(na.get("aggregates")), "%d aggregate%s"),
        (dark(na.get("volumes")), "%d volume%s"),
        (dark(nodes), "%d NetApp node%s"),
        (sum((n.get("cluster"), n.get("node")) not in with_disks for n in nodes) if disks.get("available") else 0,
         "disks of %d NetApp node%s"),
        (dark(na.get("snapmirror")), "%d SnapMirror cop%s", "y", "ies"),
    )
    return ", ".join(text % (n, (ends or ("", "s"))[n != 1]) for n, text, *ends in rows if n)


def _worst(items, field="pct"):
    row = max((x for x in items if _number(x.get(field))), key=lambda x: x[field], default=None)
    if row:
        return {"id": row.get("id"), "name": row.get("name"), "pct": row[field], "sev": row.get("sev") or "unknown",
                "days_text": row.get("days_text") if _number(row.get("days")) else None}
    return None


def counted_storage(model, luns=None):
    """Server selection for all centers or a single center's gauges and tables."""
    na = model.get("netapp") or {}
    rows = {"ds": model.get("datastores") or [], "aggr": na.get("aggregates") or [], "vol": na.get("volumes") or []}
    if luns is None:
        luns = [lun for v in rows["vol"] for lun in v.get("lun_rows", []) if not (lun.get("hx") or {}).get("quiet")]
    rows["lun"] = luns
    gauges = {}
    for kind in ("ds", "aggr", "vol"):
        field = "used_pct" if kind == "ds" else "pct"

        def rank(r):
            return (2 if r[field] >= r.get("crit", 101) else 1 if r[field] >= r.get("warn", 101) else 0, r[field])

        winner = max((r for r in rows[kind] if _number(r.get(field))), key=rank, default={})
        gauges[kind] = winner.get("id")
    return dict(counted={k: [r["id"] for r in items] for k, items in rows.items()},
                fullest=gauges, totals={k: len(items) for k, items in rows.items()})


def _lamp(name, feeds, problems, complete, present, family):
    if not present and family and all(_fresh(f) for f in family):
        # Every source of this kind was read and none of them has anything here.
        return {"name": "", "present": False, "read": True, "age_text": "", "as_of": "", "state": "none", "problems": []}
    read = bool(feeds and complete and all(_fresh(f) for f in feeds) and not any(p.get("not_read") for p in problems))
    oldest = _oldest(feeds)
    state = next((p["sev"] for p in problems if p["pri"] != "P3"), "ok")
    if not read and state != "crit":        # an open critical stays red, like the headline
        state = "notread"
    return {"name": name, "present": bool(present), "read": read, "age_text": oldest.get("age_text") or "", "as_of": oldest.get("as_of") or "",
            "state": state, "problems": [p["id"] for p in problems]}


def _over_volume_warn_limit(v, na):
    limit = v.get("warn") if _number(v.get("warn")) else na.get("vol_warn")
    # The open cause supplies the priority. Reserve overflow can make the volume itself red.
    return (v.get("id") and not v.get("stale")
            and _number(v.get("pct")) and _number(limit) and v["pct"] >= limit)


def _warnings(volumes, na, causes):
    warnings = [c for c in causes if c["pri"] == "P2"]
    eligible = {v["id"]: v for v in volumes if _over_volume_warn_limit(v, na)}
    rolled, other = [], []
    for c in warnings:
        if (c["kind"] == "capacity" and c["obj_kind"] == "vol" and c["obj_id"] in eligible
                and c.get("hide_target", {}).get("kind") != "snap"):
            rolled.append(eligible[c["obj_id"]])
        else:
            other.append(c)
    return rolled, other


def _centers(model, causes, by_id, luns=None):
    na = model.get("netapp") or {}
    feeds = model.get("feeds") or ()
    db = [f for f in feeds if f.get("kind") == "ontap_db"]
    disks = na.get("disks") or {}
    minimum = disks.get("min_spares")
    result = []
    centers = list(model.get("centers") or ())
    if model.get("has_no_site") and not any(not c.get("code") for c in centers):
        centers.append({"code": "", "place": "No center"})
    for center in centers:
        code = center.get("code") or ""

        def local(rows):
            return [r for r in rows or () if _site(r) == code]

        problems = local(causes)
        vm_problems, na_problems = [], []
        for p in problems:
            storage = p["obj_kind"] in ("vol", "aggr", "node", "snapmirror")
            if not p["obj_kind"]:
                storage = by_id[p["alerts"][0]].get("source") == "ontap"
            (na_problems if storage or p["kind"] == "drift" else vm_problems).append(p)
        vcs = local(model.get("vcenters"))
        names = {v.get("name") for v in vcs}
        vm_feeds = [f for f in feeds if f.get("kind") == "vcenter" and
                    (f.get("name") or "").removeprefix("vCenter ") in names]
        hosts = [h for v in vcs for cl in v.get("clusters") or () for h in cl.get("hosts") or ()]
        clusters = local((model.get("vmware") or {}).get("clusters"))
        stores = local(model.get("datastores"))
        vm = _lamp(", ".join(v.get("short") or v.get("name") or "" for v in vcs), vm_feeds, vm_problems,
                   len(vm_feeds) == len(vcs) and all(v.get("up") and v.get("fresh") == "ok" for v in vcs)
                   and not any(r.get("stale") for r in hosts + stores),
                   vcs or hosts or clusters or stores or vm_problems,
                   [f for f in feeds if f.get("kind") == "vcenter"])
        states = Counter(h.get("state") or "unknown" for h in hosts)
        vm.update(hosts_total=len(hosts) if hosts or vm["read"] else None,
                  hosts_up=states["ok"] + states["warn"] if vm["read"] else None,
                  hosts_down=states["down"] if vm["read"] else None,
                  hosts_maint=states["maint"] if vm["read"] else None,
                  hosts_unknown=states["unknown"] if vm["read"] else len(hosts) or None,
                  clusters=len(clusters) if vm["read"] else None,
                  n1_short=[cl.get("name") for cl in clusters if cl.get("n_plus_one") is False],
                  ds_total=len(stores) if stores or vm["read"] else None,
                  ds_worst=_worst(stores, "used_pct") if vm["read"] else None,
                  ds_unreachable=[d.get("name") for d in stores if d.get("accessible") is False],
                  cert_days=min((v["cert_days"] for v in vcs if _number(v.get("cert_days"))), default=None)
                  if vm["read"] else None)

        aggrs, vols, nodes = (local(na.get(k)) for k in ("aggregates", "volumes", "nodes"))
        disk_rows = local(disks.get("rows"))
        copies = [s for s in na.get("snapmirror") or () if code in (s.get("src_site") or "", s.get("dst_site") or "")]
        items = aggrs + vols + nodes + disk_rows + local(na.get("versions"))
        owners = sorted({x["cluster"] for x in items if x.get("cluster")})
        live = [f for f in feeds if f.get("kind") == "ontap" and _site(f) == code]
        net = _lamp(", ".join(owners) or center.get("netapp", ""), live + db, na_problems,
                    bool(live or items or copies or na_problems) and not na.get("db_old")
                    and not any(r.get("stale") for r in items + copies),
                    center.get("netapp") or live or items or copies or na_problems,
                    [] if na.get("db_old") else [f for f in feeds if f.get("kind") in ("ontap", "ontap_db")])
        known = net["read"]
        net.update(aggr_total=len(aggrs) if known else None, aggr_worst=_worst(aggrs) if known else None,
                   vol_total=len(vols) if known else None, vol_worst=_worst(vols) if known else None,
                   nodes=len(nodes) if known else None, takeover_off=[n.get("node") for n in nodes if n.get("takeover_ok") is False],
                   disks_failed=sum(d["failed"] for d in disk_rows) if known and disk_rows and
                   not disks.get("unread_count") and all(_number(d.get("failed")) for d in disk_rows) else None,
                   spares_low=[d.get("node") for d in disk_rows if _number(minimum) and
                               _number(d.get("spares")) and d["spares"] < minimum],
                   sm_total=len(copies) if known else None,
                   sm_ok=sum(s.get("sev") == "ok" for s in copies) if known else None,
                   sm_lag=sum("lagging" in (s.get("health_label") or "").lower() for s in copies) if known else None,
                   sm_broken=sum((s.get("state") or "").lower().replace("_", "-") == "broken-off"
                                 for s in copies) if known else None)
        counts = Counter(p["pri"] for p in problems)
        # 1.194.0: volume warnings roll up into one row per Overview view so tab/banner counts match rows.
        local_warn_vols, local_other_p2 = _warnings(vols, na, problems)
        result.append(dict(code=code, place=center.get("place") or "", vmware=vm, netapp=net,
                           p1=counts["P1"], p2=len(local_other_p2) + (1 if local_warn_vols else 0), p3=counts["P3"]))
        if "hx" in model:
            storage = dict(datastores=stores, netapp=dict(aggregates=aggrs, volumes=vols))
            result[-1].update(counted_storage(storage, local(luns) if luns is not None else None))
    return result


def build_glance(model, luns=None, hide=None, rows=None):
    """Project only alerts.items and inventory that survived this viewer's scope."""
    if "hx" in model:
        # A second projection of a page document can contain grey rows.
        na = model.get("netapp") or {}
        def counted(rows):
            return [r for r in rows or () if not (r.get("hx") or {}).get("quiet")]
        model = dict(model, datastores=counted(model.get("datastores")),
                     netapp=dict(na, aggregates=counted(na.get("aggregates")), volumes=counted(na.get("volumes")),
                                 snapmirror=counted(na.get("snapmirror"))))
    alerts = [a for a in (model.get("alerts") or {}).get("items") or () if a.get("pri") in ALERT_SEV_RANK]
    if rows is None:
        rows = page_causes(model, alerts, hide)
    causes = [c for c in rows if not c.get("ack")]
    centers = _centers(model, causes, {a.get("id") or a.get("key") or "": a for a in alerts}, luns)
    read = _read(model)
    na = model.get("netapp") or {}
    warn_vols, other_p2 = _warnings(na.get("volumes") or (), na, causes)
    counts = {pri.lower(): sum(c["pri"] == pri for c in causes) for pri in ALERT_SEV_RANK}
    counts["p2"] = len(other_p2) + (1 if warn_vols else 0)
    counts["alerts"] = sum(len(c["alerts"]) for c in causes)
    incomplete = (not read["total"] or read["not_read"] or any(c.get("not_read") for c in rows)
                  or any(not v.get("up") or v.get("fresh") != "ok" for v in model.get("vcenters") or ())
                  or any((na.get(k) or {}).get("unread_count") for k in ("disks", "perf", "ems")))
    unknown = _unknown(model)
    incomplete = incomplete or bool(unknown)
    missing = ", ".join(f["name"] for f in read["not_read"])
    gap = (missing + " late or not read: unknown, not OK." if missing else
           "No vCenter or NetApp sources configured yet." if not read["total"] else
           unknown + " not read: unknown, not OK." if unknown else "Some readings are missing: unknown, not OK.")
    if counts["p1"]:
        top = " · ".join(c["short"] for c in causes[:3] if c["pri"] == "P1")
    else:
        p2_items = (["%s at or over warn limit" % _count(len(warn_vols), "volume")] if warn_vols else []) + [c["short"] for c in other_p2]
        top = " · ".join(p2_items[:3])
    if counts["p1"]:
        # Open criticals stay red. A late feed is added to the headline, it never replaces them.
        sev = "crit"
        text = "%s now: %s." % ("1 critical problem needs action" if counts["p1"] == 1 else
                                "%d critical problems need action" % counts["p1"], top)
        named = [c["title"].removesuffix(" cannot be read") for c in causes[:3] if c["title"].endswith(" cannot be read")]
        if incomplete and not (missing and all(any(n in f["name"] for n in named) for f in read["not_read"])):
            text += " Also " + gap
    elif incomplete:
        sev = "notread"
        text = gap[:1].upper() + gap[1:] + (" %s: %s." % (_count(counts["p2"], "warning"), top) if counts["p2"] else "")
    elif counts["p2"]:
        sev = "warn"
        text = "Nothing critical. %s to plan: %s." % (_count(counts["p2"], "warning"), top)
    else:
        sev, text = "ok", "All good. No open critical problems or warnings."
    excluded = (model.get("hx") or {}).get("n", {}).get("notCounted", 0)
    if excluded:
        text += " - %d not counted (ignored or hidden)" % excluded
    sub = "%d critical · %d warnings · %d housekeeping · %d of %d feeds fresh" % (
        counts["p1"], counts["p2"], counts["p3"], read["ok"], read["total"])
    worked = sum(bool(c.get("ack")) for c in rows)
    if worked:
        sub += " · %d being worked" % worked
    return {"causes": rows, "center_health": centers, "read": read, "counts": counts,
            "verdict": {"sev": sev, "text": text, "sub": sub, "incomplete": bool(incomplete)}}
