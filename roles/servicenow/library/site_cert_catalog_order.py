#!/usr/bin/python
"""Order one catalog item and keep a discoverable attachment for each member CSR."""
import base64
import json
import os
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def upload(call, table, target, name, data, mime):
    query = urlencode({"table_name": table, "table_sys_id": target, "file_name": name})
    status, result = call("POST", "now/attachment/file?" + query, data, mime)
    attachment = result.get("sys_id", "") if status in (200, 201) and isinstance(result, dict) else ""
    return attachment, status


def upload_csr(call, table, target, csr):
    name = csr["order_name"]
    data = csr["csr"].encode()
    attachment, status = upload(call, table, target, name, data, csr["content_type"])
    if not attachment and csr.get("retry_txt") and not name.endswith(".txt"):
        name = os.path.splitext(name)[0] + ".txt"
        attachment, status = upload(call, table, target, name, data, "text/plain")
    return attachment, status, name


def order_group(call, csrs, bundle, catalog, answers, upload_table):
    first = csrs[0]
    question = catalog["csr_var"]
    staging = uuid.uuid4().hex
    rows = {c["key"]: dict(host=c["host"], file_name=c["file_name"], name=c["order_name"]) for c in csrs}
    result = dict(rows=rows, messages=[], ritm={})

    def failure(reason):
        for row in rows.values():
            row.update(status="failed", why=reason)
        return result

    def order(attachment):
        variables = dict(answers)
        if question:
            variables[question] = attachment
        return call("POST", "sn_sc/servicecatalog/items/" + quote(catalog["id"], safe="") + "/order_now",
                    {"sysparm_quantity": "1", "variables": variables})

    attachment = ""
    zip_question = False
    zip_data = base64.b64decode(bundle["b64"]) if bundle else None
    if question and bundle:
        attachment, status = upload(call, upload_table, staging, bundle["filename"], zip_data, "application/zip")
        zip_question = bool(attachment)
    if zip_question:
        status, response = order(attachment)
        # Retry only a definitive form rejection. A timeout or server error may have created a request.
        if status in (400, 403, 413, 415, 422):
            zip_question = False
    if not zip_question:
        if question:
            if bundle:
                result["messages"].append("INFO SA-CERTREQ-08: ZIP refused for the catalog question (HTTP %s). "
                                          "Using %s for the question and attaching the ZIP to the RITM."
                                          % (status, first["order_name"]))
            attachment, status, _ = upload_csr(call, upload_table, staging, first)
            if not attachment:
                return failure("the first CSR could not be uploaded for the question (HTTP %s)" % status)
        status, response = order(attachment)
    if status != 200 or not isinstance(response, dict):
        detail = response.get("message", "") if isinstance(response, dict) else response
        return failure("the catalog order failed (HTTP %s): %.200s" % (status, detail))
    req = response.get("request_id") or response.get("sys_id")
    number = response.get("request_number") or response.get("number") or req
    if not req:
        return failure("catalog returned no request ID; check ServiceNow before retrying")
    status, items = call("GET", "now/table/sc_req_item?" + urlencode({
        "sysparm_query": "request=" + req, "sysparm_fields": "sys_id,number", "sysparm_limit": 1}))
    ritm = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
    if status != 200 or not (ritm.get("sys_id") and ritm.get("number")):
        return failure("ordered %s, but its RITM ID and number could not be read; check ServiceNow before retrying" % number)
    result["ritm"] = {"id": ritm["sys_id"], "number": ritm["number"]}
    if bundle and not zip_question:
        uploaded, status = upload(call, "sc_req_item", ritm["sys_id"], bundle["filename"], zip_data, "application/zip")
        if not uploaded:
            result["messages"].append("INFO SA-CERTREQ-02: %s refused the ZIP attachment (HTTP %s)."
                                      % (ritm["number"], status))
    for csr in csrs:
        row = rows[csr["key"]]
        row.update(number=ritm["number"], request=number, status="ordered", again="", csr_where="attached to the request")
        # A question's CSR may already be visible to the next run's duplicate check.
        if question and not zip_question and csr is first:
            status, found = call("GET", "now/attachment?" + urlencode({
                "sysparm_query": csr["query"], "sysparm_fields": "table_sys_id", "sysparm_limit": 20}))
            if status == 200 and isinstance(found, list) and any(
                    isinstance(entry, dict) and entry.get("table_sys_id") == ritm["sys_id"] for entry in found):
                continue
        attached, status, name = upload_csr(call, "sc_req_item", ritm["sys_id"], csr)
        if attached:
            row["name"] = name
        else:
            row.update(status="failed", why="attach %s to %s by hand (HTTP %s) so the next run can find it"
                       % (name, ritm["number"], status))
    return result


def main():
    module = AnsibleModule(argument_spec=dict(
        url=dict(required=True), user=dict(required=True), password=dict(required=True, no_log=True),
        validate_certs=dict(type="bool", default=True), ca_path=dict(type="path"), timeout=dict(type="int", default=30),
        csrs=dict(type="list", elements="dict", required=True), bundle=dict(type="dict", required=True),
        catalog=dict(type="dict", required=True), answers=dict(type="dict", required=True), upload_table=dict(required=True)))
    p = module.params

    def call(method, path, body=None, mime="application/json"):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        try:
            with open_url(p["url"] + "/api/" + path, method=method, data=data,
                          headers={"Accept": "application/json", "Content-Type": mime},
                          url_username=p["user"], url_password=p["password"], force_basic_auth=True,
                          validate_certs=p["validate_certs"], ca_path=p["ca_path"], timeout=p["timeout"],
                          follow_redirects="none") as response:
                status, raw = response.status, response.read()
        except HTTPError as error:
            status, raw = error.code, error.read()
        except (URLError, OSError):
            return 0, "connection failed"
        try:
            payload = json.loads(raw)
            return status, payload.get("result", payload.get("error", {}))
        except (ValueError, AttributeError):
            return status, {}

    result = order_group(call, p["csrs"], p["bundle"], p["catalog"], p["answers"], p["upload_table"])
    module.exit_json(changed=bool(result["ritm"]), **result)


if __name__ == "__main__":
    main()
