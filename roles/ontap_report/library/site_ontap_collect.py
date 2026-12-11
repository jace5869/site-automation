#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read NetApp ONTAP clusters through their REST API - GET only, Python's standard library only
(no collection needed). For each cluster, run each query, page through the records, and keep
going when one fails: the report shows what could not be read and why."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_ontap_collect
short_description: Read NetApp ONTAP clusters through the REST API (GET only)
description:
  - For each cluster, runs the given queries (path, fields, filters) with HTTP GET only and
    follows the pages (_links.next). This module cannot change anything on a cluster - it refuses
    any other HTTP method.
  - A query whose fields this ONTAP version does not know (HTTP 400) is asked again with
    ignore_unknown_fields=true (ONTAP 9.11+), then with its fallback_fields (or fields=*); the result
    is then marked reduced. Any other failure is recorded for that query and the others still run. A cluster that cannot be reached is recorded once; its other queries are skipped.
  - A request that gets no answer in time is asked once more. When the cluster has already answered,
    a query that still times out is recorded for that query alone and the others still run (a big
    cluster can be slow on one table); after two such in a row the cluster is recorded as unreachable.
  - The reason a cluster cannot be read says what to do (DNS, port, proxy, certificate, TLS).
  - Keys of /api/private/cli/ records (the CLI passthrough) are returned with underscores.
  - The account comes from ONTAP_USERNAME and ONTAP_PASSWORD (an AAP "NetApp ONTAP" credential).
    A read-only ONTAP role is enough.
options:
  clusters: {description: Cluster management addresses (names or IPs)., type: list, elements: str, required: true}
  queries:
    description: "Queries: key (name of the result), path (/api/...), fields (list), query (dict of filters), max (most records to read, 0 for all pages), fallback_fields and fallback_query (the last try, for older ONTAP), or explicit field_sets for older projections."
    type: list
    elements: dict
    required: true
  validate_certs: {description: Check the clusters' certificates., type: bool, default: true}
  ca_path: {description: A CA file to check them with (e.g. your own CA)., type: str}
  timeout: {description: Seconds for one request., type: int, default: 30}
  tls_legacy:
    description: "Connect to older ONTAP whose TLS the execution environment refuses by default (legacy renegotiation, small keys, SHA-1): OpenSSL 3's UNSAFE_LEGACY_RENEGOTIATION_DISABLED and the like."
    type: bool
    default: false
author: site automation
'''

RETURN = r'''
clusters:
  description: One entry per cluster.
  type: list
  returned: always
  sample: [{address: cluster1.example.mil, reachable: true, error: "",
            data: {nodes: {records: [{name: node1, state: up}], error: "", reduced: false, truncated: false}}}]
'''

from decimal import Decimal
from email.utils import parsedate_to_datetime
from http.client import HTTPException

import base64
import json
import os
import re
import ssl
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.six.moves.urllib.error import HTTPError, URLError
from ansible.module_utils.six.moves.urllib.parse import urlencode, urljoin, urlsplit
from ansible.module_utils.six.moves.urllib.request import Request, build_opener, HTTPSHandler
from ansible.module_utils.site_ontap import Failed, NoRedirect, Unreachable, error_text, explain, kind_of, ssl_context   # noqa: F401 - shared with site_ontap_volume (1.123.0)

from ansible.module_utils.site_ontap_snapshots import snaplock_field


def underscore_keys(v):
    """{"lag-time": 1} -> {"lag_time": 1}, all the way down (the CLI passthrough uses CLI names)."""
    if isinstance(v, dict):
        return {str(k).replace("-", "_"): underscore_keys(x) for k, x in v.items()}
    if isinstance(v, list):
        return [underscore_keys(x) for x in v]
    return v


def build_url(address, path, fields=None, query=None, page=None):
    q = dict(query or {})
    if fields:
        q["fields"] = ",".join(fields)
    if page:
        q["max_records"] = str(page)
    base = address if "://" in address else "https://" + address
    return base.rstrip("/") + path + ("?" + urlencode(q, safe="*|,.:=><!") if q else "")


class Client(object):
    """GET only. One instance per cluster."""

    def __init__(self, address, user, password, context, timeout, opener=None, retries=1):
        self.address, self.timeout, self.retries = address, timeout, retries
        self.auth = "Basic " + base64.b64encode(("%s:%s" % (user, password)).encode("utf-8")).decode("ascii")
        self.opener = opener or build_opener(HTTPSHandler(context=context), NoRedirect())
        self.response_date = None

    def get(self, url):
        """(status, body). Raises Unreachable when the cluster does not answer at all."""
        if not url.startswith("http"):
            url = (self.address if "://" in self.address else "https://" + self.address).rstrip("/") + url
        req = Request(url, headers={"Authorization": self.auth, "Accept": "application/json"})
        req.get_method = lambda: "GET"          # this module never sends anything but GET
        tries = 0
        while True:
            try:
                r = self.opener.open(req, timeout=self.timeout)
                self.response_date = getattr(r, "headers", {}).get("Date")
                return r.getcode(), r.read().decode("utf-8", "replace")
            except Failed as exc:  # NoRedirect refused the response before the opener sent a second request.
                raise Unreachable(str(exc))
            except HTTPError as e:
                try:
                    body = e.read()
                except Exception:  # keep the sensor endpoint's status for field retries and CLI fallback
                    if urlsplit(url).path not in ("/api/cluster/sensors", "/api/private/cli/system/node/environment/sensors"):
                        raise
                    body = b""
                return e.code, body.decode("utf-8", "replace")
            except (URLError, ssl.SSLError, OSError, HTTPException) as e:
                kind = kind_of(e)
                if kind == "timeout" and tries < self.retries:
                    tries += 1
                    continue
                raise Unreachable(str(getattr(e, "reason", e)) or e.__class__.__name__, kind)


def attempts(q):
    """The ways to ask, in order: the fields as given; then the same with ignore_unknown_fields=true
    (ONTAP 9.11+ drops the fields it does not know); then the query's fallback_fields, or fields=*
    (never on the CLI passthrough, which refuses fields=*)."""
    fields = list(q.get("fields") or [])
    query = dict(q.get("query") or {})
    out = [(fields, query)]
    if q["key"].startswith("snapshot_"):
        return out
    if q.get("field_sets"):
        # Each explicit projection identifies exactly which protection fields the cluster accepted.
        return out + [(list(f), query) for f in q["field_sets"]]
    if fields:
        out.append((fields, dict(query, ignore_unknown_fields="true")))
        last = dict(q["fallback_query"]) if q.get("fallback_query") is not None else query
        if q.get("fallback_fields"):
            out.append((list(q["fallback_fields"]), last))
        elif not q["path"].startswith("/api/private/cli/"):
            out.append((["*"], last))
    return out


def run_query(client, q):
    """One query (pages followed) -> {records, error, reduced, truncated, at}. reduced: the first way
    was refused (HTTP 400) and a later one answered - some columns may be empty."""
    cap = int(q.get("max", 10000))
    page = min(cap, 1000) if cap > 0 else 1000
    if q["key"] == "snapshot_cluster":
        page = None  # /api/cluster is a singleton
    out = {"records": [], "error": "", "reduced": "", "truncated": False, "at": time.time()}
    ways = attempts(q)
    n = 0
    url = build_url(client.address, q["path"], ways[0][0], ways[0][1], page)
    origin = urlsplit(url)
    visited = set()
    while url:
        if url in visited:
            out["error"] = "ONTAP repeated a page link"
            break
        visited.add(url)
        try:
            code, body = client.get(url)
        except Unreachable as e:
            if not out["records"]:
                raise
            out["error"] = explain(str(e), e.kind, client.address, getattr(client, "timeout", "?"))
            break
        if code == 400 and not out["records"] and n + 1 < len(ways):
            out["reduced"] = out["reduced"] or error_text(code, body)
            n += 1
            url = build_url(client.address, q["path"], ways[n][0], ways[n][1], page)
            continue
        if code == 401:
            raise Unreachable("the ONTAP account was refused (HTTP 401): check the NetApp ONTAP credential - the user exists "
                              "on this cluster, with the http application, unlocked", "auth")
        if code >= 300:
            out["error"] = error_text(code, body) + (" - the account's role may not allow this" if code == 403 else "")
            break
        try:
            data = json.loads(body or "{}")
        except ValueError:
            out["error"] = "not JSON: " + (body or "")[:200]
            break
        snapshot_collection = q["key"] == "snapshots" or (q["key"].startswith("snapshot_") and q["key"] != "snapshot_cluster")
        if snapshot_collection:
            if not isinstance(data, dict) or not isinstance(data.get("records"), list):
                out["error"] = "ONTAP did not return a snapshot collection"
                break
            if data.get("errors") or data.get("error"):
                out["error"] = "ONTAP returned a partial snapshot collection: " + str(data.get("errors") or data["error"])[:300]
            links = data.get("_links", {})
            if not isinstance(links, dict) or ("next" in links and not (
                    isinstance(links["next"], dict) and isinstance(links["next"].get("href"), str) and links["next"]["href"])):
                out["error"] = "ONTAP returned an incomplete snapshot page link"
                break
            if data.get("num_records", len(data["records"])) != len(data["records"]):
                out["error"] = "ONTAP returned an incomplete snapshot page"
                break
        if q["key"] == "snapshots" and "clock" not in out:
            try:
                clock = parsedate_to_datetime(client.response_date)
                out["clock"] = clock.isoformat() if clock.tzinfo else None
            except (TypeError, AttributeError, ValueError, IndexError, OverflowError):
                out["clock"] = None
        if not isinstance(data, dict):
            break
        recs = data["records"] if "records" in data else [data]
        if q["path"].startswith("/api/private/cli/"):
            recs = underscore_keys(recs)
        out["records"].extend(recs)
        nxt = ((data.get("_links") or {}).get("next") or {}).get("href")
        if cap > 0 and len(out["records"]) >= cap:
            out["truncated"] = bool(nxt) or len(out["records"]) > cap
            out["records"] = out["records"][:cap]
            break
        url = urljoin(url, nxt) if nxt else None
        if url:
            target = urlsplit(url)
            if (target.scheme, target.netloc.lower()) != (origin.scheme, origin.netloc.lower()) or not target.path.startswith("/api/"):
                out["error"] = "ONTAP returned a page link outside this cluster's API"
                break
    if q.get("field_sets"):
        out["fields"] = ways[n][0]
    if out["reduced"] and not out["error"]:
        out["reduced"] = "reduced detail - ONTAP refused a field (%s)" % out["reduced"]
    elif out["error"]:
        out["reduced"] = ""
    return out


def cli_size_bytes(value):
    """CLI display units use powers of 1024. Keep zero distinct from an unread size."""
    if type(value) is int:
        return value if 0 <= value < 2**64 else None
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(B|[KMGTPE]I?B)", value.strip(), re.I)
    if not match:
        return None
    power = "BKMGTPE".index(match.group(2)[0].upper())
    size = Decimal(match.group(1)) * 1024**power
    return int(size) if size < 2**64 else None


def attach_cli_sizes(client, svm, records):
    """The CLI read is optional. Only join records from a successful read of this SVM."""
    for row in records:
        if isinstance(row, dict):
            row["cli_size"] = None
    try:
        result = run_query(client, {"key": "snapshot_cli_sizes", "path": "/api/private/cli/volume/snapshot",
                                    "query": {"vserver": svm}, "fields": ["size"], "max": 0})
    except Exception as exc:
        return str(exc) or type(exc).__name__
    if result["error"]:
        return result["error"]
    sizes = {}
    for row in result["records"]:
        if (isinstance(row, dict) and row.get("vserver") == svm and
                isinstance(row.get("volume"), str) and isinstance(row.get("snapshot"), str)):
            sizes[row["volume"], row["snapshot"]] = cli_size_bytes(row.get("size"))
    for row in records:
        if isinstance(row, dict):
            volume, owner = row.get("volume"), row.get("svm")
            if (isinstance(owner, dict) and owner.get("name") == svm and isinstance(volume, dict) and
                    isinstance(volume.get("name"), str) and isinstance(row.get("name"), str)):
                row["cli_size"] = sizes.get((volume["name"], row["name"]))
    return ""


def per_svm(client, q, volumes):
    """1.164.0: ONTAP refuses /api/storage/volumes/*/snapshots without svm.name ("required field for bulk requests"):
    one query per SVM of the volume list, merged. Any SVM's error is the whole read's error (a partial list never
    replaces the surveys)."""
    svms = sorted({((r.get("svm") or {}).get("name") or "") for r in volumes.get("records") or [] if isinstance(r, dict)} - {""})
    # a partial volume list still reads the SVMs it named; its error stays, so the read counts as incomplete
    out = {"records": [], "error": "", "reduced": "", "truncated": False, "at": time.time()}
    for svm in svms:
        one = run_query(client, dict(q, query=dict(q.get("query") or {}, **{"svm.name": svm})))
        if one["records"]:
            size_error = attach_cli_sizes(client, svm, one["records"])
            if size_error:
                out.setdefault("size_note", "SVM %s: %s" % (svm, size_error))
        out["records"].extend(one["records"])
        out["truncated"] = out["truncated"] or one["truncated"]
        if "clock" in one and "clock" not in out:
            out["clock"] = one["clock"]
        if one.get("fields") is not None:
            out["fields"] = one["fields"]
        if one["reduced"] and not out["reduced"]:
            out["reduced"] = one["reduced"]
        if one["error"]:
            out["error"] = "SVM %s: %s" % (svm, one["error"])
            break
    if volumes.get("error") and not out["error"]:
        out["error"] = "volume list for the snapshot read: " + volumes["error"]
    if "clock" not in out:
        out["clock"] = None
    return out


def collect(client, queries):
    """Every query of one cluster -> {reachable, error, data}; each query's result has the seconds it took."""
    res = {"address": client.address, "reachable": True, "error": "", "data": {}}
    answered, slow = False, 0
    for q in queries:
        primary = res["data"].get("sensors", {})
        if q["key"] == "sensors_cli" and (not primary.get("error") or primary.get("records")):
            continue
        started = time.time()
        try:
            if q["key"] == "snapshots":
                cluster = res["data"].get("snapshot_cluster", {}).get("records") or [{}]
                fields = list(q["fields"])
                try:
                    fields.append(snaplock_field(cluster[0]))
                except ValueError:
                    pass  # return view-only rows when the cluster version is unknown
                basic = [f for f in fields if f not in ("snaplock", "snaplock_expiry_time", "expiry_time")]
                q = dict(q, fields=fields, field_sets=[[f for f in fields if f != "size"], basic,
                                                       [f for f in basic if f != "size"]])
            if q["key"] == "snapshots":
                res["data"][q["key"]] = per_svm(client, q, res["data"].get("snapshot_volumes") or {})
            else:
                res["data"][q["key"]] = run_query(client, q)
            res["data"][q["key"]]["seconds"] = round(time.time() - started, 1)
            answered, slow = True, 0
        except Unreachable as e:
            if q["key"] in ("sensors", "sensors_cli"):
                res["data"][q["key"]] = {"records": [], "error": explain(str(e), e.kind, client.address,
                                                                         getattr(client, "timeout", "?"))}
                continue
            # the cluster answered before: one slow table is that table's problem, not the cluster's
            if answered and e.kind == "timeout" and slow < 1:
                slow += 1
                res["data"][q["key"]] = {"records": [], "error": "no answer within %s s, asked twice - ontap_timeout: 120 "
                                         "gives it longer" % getattr(client, "timeout", "?"),
                                         "reduced": "", "truncated": False, "at": time.time(),
                                         "seconds": round(time.time() - started, 1)}
                continue
            res["reachable"] = False
            res["error"] = explain(str(e), e.kind, client.address, getattr(client, "timeout", "?"))
            break
    return res


def main():
    module = AnsibleModule(
        argument_spec=dict(clusters=dict(type="list", elements="str", required=True),
                           queries=dict(type="list", elements="dict", required=True),
                           validate_certs=dict(type="bool", default=True), ca_path=dict(type="str"),
                           timeout=dict(type="int", default=30), tls_legacy=dict(type="bool", default=False)),
        supports_check_mode=True,
    )
    p = module.params
    user, password = os.environ.get("ONTAP_USERNAME", ""), os.environ.get("ONTAP_PASSWORD", "")
    if not user or not password:
        module.fail_json(msg='No ONTAP account: attach a credential of type "NetApp ONTAP" to this job template '
                             '(aap/credential_types/netapp_ontap.yml).')
    if not p["clusters"]:
        module.fail_json(msg="ontap_clusters is empty: list the clusters' management addresses (docs/NETAPP.md).")
    for q in p["queries"]:
        if not str(q.get("path", "")).startswith("/api/") or not q.get("key"):
            module.fail_json(msg="a query needs a key and a path under /api/: %s" % q)
    context = ssl_context(p["validate_certs"], p["ca_path"], p["tls_legacy"])
    started = time.time()
    out = []
    for address in p["clusters"]:
        res = collect(Client(address, user, password, context, p["timeout"]), p["queries"])
        out.append(res)
    module.exit_json(changed=False, clusters=out, seconds=round(time.time() - started, 1),
                     read_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)))


if __name__ == "__main__":
    main()
