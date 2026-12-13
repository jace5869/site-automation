#!/usr/bin/python
"""Publish one confirmed demand request. The sync module remains GET-only."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import datetime
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible.module_utils import site_report_db as report_db
except ImportError:  # unit-test import outside Ansible
    AnsibleModule = None
    report_db = None


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ssl_context(validate_certs, ca_path):
    if not validate_certs:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ca = ca_path if ca_path and os.path.isfile(ca_path) and os.path.getsize(ca_path) > 0 else None
    return ssl.create_default_context(cafile=ca)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects so Basic credentials are never forwarded elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "Redirects are refused by ServiceNow publish",
            headers,
            fp,
        )


def _normalize_https_url(sn_url):
    clean_url = str(sn_url or "").strip().rstrip("/")
    if not clean_url:
        raise ValueError("ServiceNow URL (SN_HOST) is empty.")
    if "://" in clean_url:
        if not clean_url.lower().startswith("https://"):
            raise ValueError("ServiceNow URL must use https:// (cleartext http:// and other schemes are refused).")
    else:
        clean_url = "https://" + clean_url
    parsed = urllib.parse.urlsplit(clean_url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError("ServiceNow URL must be a valid https:// host URL.")
    return clean_url


def _make_opener(validate_certs, ca_path):
    ctx = _ssl_context(validate_certs, ca_path)
    return urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=ctx))


FIX = {
    2: "Select a queued publish ID from Demands. Never replay a claimed request.",
    3: "Check report DB access and inspect history before sending anything again.",
    4: "Check SN_HOST, writer credentials, CA and read access to the demand number.",
    5: "Check work note permissions and the mapped state value on dmn_demand.",
    6: "Check the selected file, its unique name and attachment read/upload permissions.",
    7: "New file uploaded. Verify both files and remove the old one manually.",
}


def error(code, exc=None):
    http = " (HTTP %s)" % exc.code if isinstance(exc, urllib.error.HTTPError) else ""
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
    return "SA-SNPUB-%02d%s: %s" % (code, http, FIX[code])


def client(p):
    base = _normalize_https_url(p["sn_url"]) + "/api/now/"
    if not p["sn_username"] or not p["sn_password"]:
        raise ValueError(error(4))
    auth = base64.b64encode(("%s:%s" % (p["sn_username"], p["sn_password"])).encode()).decode()
    opener = _make_opener(p["validate_certs"], p["ca_path"])

    def call(method, path, params=None, data=None, mime="application/json"):
        url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, method=method, data=data, headers={
            "Authorization": "Basic " + auth, "Accept": "application/json", "Content-Type": mime})
        with opener.open(req, timeout=p["timeout"]) as response:
            if method != "DELETE":
                return json.load(response)["result"]
    return call


def sys_id(row):
    sid = row["sys_id"]
    if not re.fullmatch("[a-fA-F0-9]{32}", sid):
        raise ValueError("Invalid sys_id")
    return sid.lower()


def publish(conn, p, check=False):
    pid = str(p["publish_id"])
    if not re.fullmatch("[1-9][0-9]{0,18}", pid):
        raise ValueError(error(2))
    cur = conn.cursor()
    sqlite = "sqlite" in type(conn).__module__

    def execute(sql, *args):
        cur.execute(sql.replace("%s", "?") if sqlite else sql, args)

    if not check:
        execute("UPDATE demand_publish SET status='running' WHERE id=%s AND status='queued'", pid)
        if cur.rowcount != 1:
            conn.rollback()
            raise ValueError(error(2))
        conn.commit()  # Durable before any remote request, including the first GET.
    execute("SELECT demand_number,note,state_to,items,status,sn_sys_id,state_from FROM demand_publish WHERE id=%s", pid)
    row = cur.fetchone()
    if not row or (check and row[4] != "queued"):
        raise ValueError(error(2))
    number, note, state, raw, _, expected_id, state_from = row
    items = json.loads(raw)
    patch = {}
    if note:
        patch["work_notes"] = note
    if state:
        patch["state"] = state
    if check:
        return dict(changed=False, msg="Check mode refuses to claim or send %s." % number,
                    results=dict(fields=list(patch), state=state, attachments=items))
    results = []
    changed = False
    table = "table/dmn_demand"
    try:
        if not expected_id or not re.fullmatch("DMNDN[0-9]{7}", number):
            raise ValueError(error(4))
        call = client(p)
        demand, = call("GET", table, dict(sysparm_query="number=" + number, sysparm_limit=2,
                                          sysparm_fields="number,sys_id,state", sysparm_display_value="all"))
        for key in ("number", "sys_id"):
            if isinstance(demand[key], dict):
                demand[key] = demand[key]["value"]
        sid = sys_id(demand)
        if demand["number"] != number or sid != expected_id.lower():
            raise ValueError(error(4))
    except Exception as exc:
        results.append(dict(item="Demand lookup", error=error(4, exc)))
    else:
        if state:
            live = demand.get("state")
            if isinstance(live, dict):
                live = live.get("display_value") or live.get("value")
            if live is None or str(live).strip() != state_from:
                del patch["state"]
                results.append(dict(item="state", error="State changed in ServiceNow (%s), not sent" %
                                    (live if live is not None else "unknown")))
        if patch:
            try:
                call("PATCH", table + "/" + sid, data=json.dumps(patch).encode())
                changed = True
                results.extend(dict(item=k, ok=True) for k in patch)
            except Exception as exc:
                results.extend(dict(item=k, error=error(5, exc)) for k in patch)
        for item in items:
            name = item["name"]
            step = 6
            try:
                execute("SELECT file_bytes,content_type,file_name FROM demand_attachments "
                        "WHERE demand_number=%s AND id=%s AND source='portal'", number, item["id"])
                data, mime, filename = cur.fetchone()
                if not data or filename != name or item["mode"] not in ("add", "replace"):
                    raise ValueError(error(6))
                old = None
                if item["mode"] == "replace":
                    files = call("GET", "attachment", dict(
                        sysparm_query="table_name=dmn_demand^table_sys_id=" + sid,
                        sysparm_fields="sys_id,file_name,table_name,table_sys_id"))
                    old, = [sys_id(f) for f in files if f["file_name"] == name and
                            f["table_name"] == "dmn_demand" and f["table_sys_id"] == sid]
                    if old != item["old_id"].lower():
                        raise ValueError(error(6))
                uploaded = call("POST", "attachment/file", dict(
                    table_name="dmn_demand", table_sys_id=sid, file_name=name),
                    bytes(data), mime or "application/octet-stream")
                new = sys_id(uploaded)
                changed = True
                if old:
                    step = 7
                    if (new == old or uploaded.get("file_name", name) != name
                            or uploaded.get("table_sys_id", sid) != sid or uploaded.get("table_name", "dmn_demand") != "dmn_demand"):
                        raise ValueError(error(7))
                    call("DELETE", "attachment/" + old)
                results.append(dict(item=name, ok=True))
            except Exception as exc:
                results.append(dict(item=name, error=error(step, exc)))

    status = "ok" if results and all(r.get("ok") for r in results) else ("partial" if changed else "failed")
    execute("UPDATE demand_publish SET status=%s,result=%s,finished_at=%s WHERE id=%s",
            status, json.dumps(results), _utc_now(), pid)
    conn.commit()
    return dict(changed=changed, status=status, results=results, msg="%s publish %s" % (number, status))


def main():
    args = dict(
        sn_url=dict(type="str", required=True),
        sn_username=dict(type="str", required=True),
        sn_password=dict(type="str", required=True, no_log=True),
        publish_id=dict(type="str", required=True),
        validate_certs=dict(type="bool", default=True),
        ca_path=dict(type="str", default=""),
        timeout=dict(type="int", default=30),
        host=dict(type="str", default=""),
        port=dict(type="int", default=3309),
        database=dict(type="str", default="site_reports"),
        user=dict(type="str", default=""),
        password=dict(type="str", default="", no_log=True),
        tls=dict(type="bool", default=False),
        ca_file=dict(type="str", default=""),
        connect_timeout=dict(type="int", default=10),
        sqlite_path=dict(type="str", default=""),
    )
    module = AnsibleModule(argument_spec=args, supports_check_mode=True)
    p = module.params
    conn = None
    try:
        if p["sqlite_path"]:
            import sqlite3
            conn = sqlite3.connect(p["sqlite_path"])
        elif p["host"] and p["user"]:
            conn, _ = report_db.connect(p)
        else:
            module.fail_json(msg=error(3))
        result = publish(conn, p, module.check_mode)
    except Exception as exc:
        module.fail_json(msg=error(2) if str(exc) == error(2) else error(3))
    finally:
        if conn:
            conn.close()
    if result.get("status", "ok") != "ok":
        result["msg"] += ". " + next((r["error"] for r in result["results"] if "error" in r), error(2))
        module.fail_json(**result)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
