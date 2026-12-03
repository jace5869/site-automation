#!/usr/bin/python
"""Best-effort Table API updates and ZIP attachments for new certificate requests."""
import base64
import difflib
import json
import os
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def assignment_group(call, team):
    fields = {"sysparm_fields": "sys_id,name", "sysparm_limit": 100}
    if "^" in team or any(char in team for char in "\r\n"):
        return "", "check the assignment group name"
    status, groups = call("GET", "table/sys_user_group?" + urlencode(dict(fields, sysparm_query="name=" + team)))
    if status != 200:
        return "", "group lookup returned HTTP %s, %s" % (status, groups)
    matches = {row["sys_id"] for row in groups if row.get("sys_id") and row.get("name", "").casefold() == team.casefold()}
    if not matches:
        # A partial token search gives better candidates than sampling only the first page of groups.
        token = max(team.split(), key=len)
        nearby_status, nearby = call("GET", "table/sys_user_group?" + urlencode(dict(fields, sysparm_query="nameLIKE" + token)))
        names = {row["name"].casefold(): row["name"] for row in nearby if row.get("name")} if nearby_status == 200 else {}
        if not names:
            sample_status, sample = call("GET", "table/sys_user_group?" + urlencode(fields))
            names = {row["name"].casefold(): row["name"] for row in sample if row.get("name")} if sample_status == 200 else {}
        suggestions = difflib.get_close_matches(team.casefold(), sorted(names), n=3, cutoff=0.5)
        hint = "did you mean %s?" % ", ".join(names[name] for name in suggestions) if suggestions else ""
        return "", "%scheck the exact name in cert_request_teams" % (hint + " " if hint else "")
    if len(matches) > 1:
        return "", "use a unique assignment group name in cert_request_teams"

    return matches.pop(), ""


def discover_tasks(call, ritm, task_wait):
    tasks = {}
    deadline = time.monotonic() + task_wait
    while True:
        offset = 0
        while True:
            params = {"sysparm_query": "request_item=" + ritm + "^ORDERBYsys_id", "sysparm_fields": "sys_id",
                      "sysparm_limit": 100, "sysparm_offset": offset}
            status, rows = call("GET", "table/sc_task?" + urlencode(params))
            if status != 200:
                return list(tasks), "catalog task lookup returned HTTP %s, %s" % (status, rows)
            for row in rows:
                if row.get("sys_id"):
                    tasks["table/sc_task/" + quote(row["sys_id"], safe="")] = None
            if len(rows) < params["sysparm_limit"]:
                break
            offset += len(rows)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return list(tasks), ""
        time.sleep(min(5, remaining))


def group_value(row):
    field = row.get("assignment_group") if isinstance(row, dict) else None
    if isinstance(field, dict):
        value = field.get("value")
        return value, field.get("display_value") or value or "(empty)"
    return field, "(not returned)" if field is None else field or "(empty)"


def assign_records(call, paths, group):
    query = "?" + urlencode({"sysparm_fields": "number,assignment_group", "sysparm_display_value": "all"})
    writes = []
    changed = False
    for path in paths:
        status, result = call("PATCH", path + query, {"assignment_group": group})
        value, label = group_value(result)
        detail = "PATCH HTTP %s, assignment_group %s" % (status, label)
        if status in (200, 204):
            if value is None:
                # A bodyless PATCH cannot establish what was set before the delayed check.
                read_status, row = call("GET", path + query)
                value, label = group_value(row)
                detail += ", initial GET HTTP %s, assignment_group %s" % (read_status, label)
                if read_status != 200:
                    detail += " (%s)" % row
            if value == group:
                changed = True
        else:
            detail += " (%s)" % result
        writes.append((path, status, value, detail))

    return writes, changed


def recheck_records(call, writes, number, group, team, recheck, messages):
    query = "?" + urlencode({"sysparm_fields": "number,assignment_group", "sysparm_display_value": "all"})
    changed = False
    time.sleep(recheck)
    complete = True
    for path, status, initial, detail in writes:
        read_status, row = call("GET", path + query)
        current, label = group_value(row)
        table = path.split("/")[1]
        record = row.get("number") if isinstance(row, dict) else None
        if isinstance(record, dict):
            record = record.get("display_value") or record.get("value")
        record = record or (number if table == "sc_req_item" else path.rsplit("/", 1)[1])
        messages.append("%s %s: %s. Recheck GET HTTP %s, assignment_group %s%s." %
                        (table, record, detail, read_status, label, " (%s)" % row if read_status != 200 else ""))
        if isinstance(status, int) and 400 <= status < 500:
            fix = " Fix: check the assignment_group write ACL on %s." % table if status == 403 else ""
            message = "INFO SA-CERTREQ-01: %s refused assignment to %s (%s).%s" % (record, team, detail, fix)
        elif status not in (200, 204) or read_status != 200 or current is None:
            message = "INFO: %s assignment to %s could not be verified." % (record, team)
        elif current == group:
            changed = True
            continue
        elif initial == group:
            cause = "a flow, business rule or the catalog task's fixed group"
            fix = "let the catalog task take its group from the RITM, or remove the fixed group"
            if table == "sc_req_item":
                cause = "a flow or business rule"
                fix = "check the flow or business rule that sets the RITM assignment group"
            message = ("INFO SA-CERTREQ-06: %s group was changed back to %s by ServiceNow (%s) after the job set %s. "
                       "Fix: ask the ServiceNow admin to %s." % (record, label, cause, team, fix))
        elif initial is None:
            message = "INFO: %s recheck found %s. The initial assignment to %s could not be verified." % (record, label, team)
        else:
            message = "INFO SA-CERTREQ-01: %s did not take assignment to %s (%s). Recheck found %s." % (
                record, team, detail, label)
        complete = False
        messages.append(message)
    return changed, complete


def followup(call, request, bundle, bundle_location, csr_in_note, task_wait=120, assign_recheck=10):
    number = request["number"]
    ritm = request["id"]
    item = "table/sc_req_item/" + quote(ritm, safe="")
    messages, notes = [], []
    changed = False
    team = request["team"]
    if team:
        group, why = assignment_group(call, team)
        complete = False
        if group:
            writes, changed = assign_records(call, [item], group)
            tasks, why = discover_tasks(call, ritm, task_wait)
            task_writes, tasks_changed = assign_records(call, tasks, group)
            verified, complete = recheck_records(call, writes + task_writes, number, group, team, assign_recheck, messages)
            changed = changed or tasks_changed or verified
        if why:
            messages.append("INFO: %s assignment to %s was incomplete: %s." % (number, team, why))
        if why or not complete:
            notes.append("please assign to " + team)
        else:
            messages.append("%s assigned to %s (RITM + %d SCTASK)" % (number, team, len(tasks)))
        if group and not why and not tasks:
            note = "No SCTASK appeared for %s within %s seconds. Assign any later SCTASK to %s." % (number, task_wait, team)
            messages.append("INFO SA-CERTREQ-07: " + note)
            notes.append(note)

    if bundle.get("ritm"):
        notes.append("CSR bundle %s was sent to %s (its work notes say where it is if ServiceNow refused it)" % (bundle["filename"], bundle["ritm"]))
    elif bundle:
        data = base64.b64decode(bundle["b64"])
        name = bundle["filename"]
        query = urlencode({"table_name": "sc_req_item", "table_sys_id": ritm, "file_name": name})
        status, _ = call("POST", "attachment/file?" + query, data, "application/zip")
        if status in (200, 201):
            changed = True
        else:
            location = bundle_location
            if not location:
                try:
                    directory = tempfile.mkdtemp(prefix="sa-csr-bundle-")
                    path = os.path.join(directory, name)
                    with open(path, "xb") as file:
                        file.write(data)
                    location = "on the job execution node at " + path
                except OSError:
                    location = "rebuild it from the individual CSR attachments"
            messages.append("INFO SA-CERTREQ-02: %s refused %s (HTTP %s), %s. Fix: check ZIP extension, size and attachment ACLs."
                            % (number, name, status, location))
            notes.append("CSR bundle %s: %s." % (name, location))

    csr_note = []
    if "csrs" in request:
        csr_note.append("Hosts: " + ", ".join(dict.fromkeys(csr["host"] for csr in request["csrs"])))
    for csr in request.get("csrs", [request["csr"]]):
        if csr.get("check") == "vmware_certs":
            csr_note.append("CSR SANs for %s: %s" % (csr["host"], ", ".join(csr.get("sans") or []) or "none"))
        if ("csrs" in request or csr_in_note) and csr.get("csr_pem"):
            csr_note.append("CSR for %s:\n%s" % (csr["host"], csr["csr_pem"]))
    if csr_note:
        notes.append("\n".join(csr_note))
    for note in notes:
        status, _ = call("PATCH", item, {"work_notes": note})
        if status in (200, 204):
            changed = True
        else:
            messages.append("INFO SA-CERTREQ-03: %s work note refused (HTTP %s). Fix: check sc_req_item.work_notes write access."
                            % (number, status))
    return changed, messages


def main():
    module = AnsibleModule(
        argument_spec=dict(url=dict(type="str", required=True), user=dict(type="str", required=True),
                           password=dict(type="str", required=True, no_log=True), validate_certs=dict(type="bool", default=True),
                           ca_path=dict(type="path"), timeout=dict(type="int", default=30),
                           task_wait=dict(type="int", default=120), assign_recheck=dict(type="int", default=10),
                           request=dict(type="dict", required=True), bundle=dict(type="dict", default={}),
                           bundle_location=dict(type="str", default=""), csr_in_note=dict(type="bool", default=True)),
        supports_check_mode=True,
    )
    if module.check_mode:
        module.exit_json(changed=False, messages=[])
    params = module.params

    def call(method, path, body=None, content_type="application/json"):
        if isinstance(body, dict):
            body = json.dumps(body).encode("utf-8")
        try:
            with open_url(params["url"] + "/api/now/" + path, method=method, data=body,
                          headers={"Accept": "application/json", "Content-Type": content_type},
                          url_username=params["user"], url_password=params["password"], force_basic_auth=True,
                          validate_certs=params["validate_certs"], ca_path=params["ca_path"], timeout=params["timeout"],
                          follow_redirects="none") as response:
                status, raw = response.status, response.read()
        except HTTPError as error:
            try:
                with error:
                    raw = error.read().decode("utf-8", errors="replace").strip()
            except OSError:
                raw = ""
            try:
                detail = json.loads(raw).get("error", {})
            except (ValueError, AttributeError):
                detail = raw
            if isinstance(detail, dict):
                detail = " - ".join(str(detail[key]) for key in ("message", "detail") if detail.get(key))
            return error.code, detail or error.reason or "no error message returned"
        except Exception as error:
            return "unavailable", str(error)
        try:
            return status, json.loads(raw).get("result", [])
        except (ValueError, AttributeError):
            return status, []

    changed, messages = followup(call, params["request"], params["bundle"], params["bundle_location"],
                                 params["csr_in_note"], max(0, params["task_wait"]), max(0, params["assign_recheck"]))
    module.exit_json(changed=changed, messages=messages)


if __name__ == "__main__":
    main()
