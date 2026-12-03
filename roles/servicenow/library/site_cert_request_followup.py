#!/usr/bin/python
"""Best-effort Table API updates and ZIP attachments for new certificate requests."""
import base64
import difflib
import json
import os
import tempfile
import time
from urllib.parse import quote, urlencode

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.urls import open_url


def assignment_targets(call, ritm, team, task_wait):
    fields = {"sysparm_fields": "sys_id,name", "sysparm_limit": 100}
    if "^" in team or any(char in team for char in "\r\n"):
        return "", [], "check the assignment group name"
    status, groups = call("GET", "table/sys_user_group?" + urlencode(dict(fields, sysparm_query="name=" + team)))
    if status != 200:
        return "", [], "check read access to sys_user_group (HTTP %s)" % status
    matches = {row["sys_id"] for row in groups if row.get("sys_id") and row.get("name", "").casefold() == team.casefold()}
    if not matches:
        # A partial token search gives better candidates than sampling only the first page of groups.
        token = max(team.split(), key=len)
        _, nearby = call("GET", "table/sys_user_group?" + urlencode(dict(fields, sysparm_query="nameLIKE" + token)))
        names = {row["name"].casefold(): row["name"] for row in nearby if row.get("name")}
        if not names:
            _, sample = call("GET", "table/sys_user_group?" + urlencode(fields))
            names = {row["name"].casefold(): row["name"] for row in sample if row.get("name")}
        suggestions = difflib.get_close_matches(team.casefold(), sorted(names), n=3, cutoff=0.5)
        hint = "did you mean %s?" % ", ".join(names[name] for name in suggestions) if suggestions else ""
        return "", [], "%scheck the exact name in cert_request_teams" % (hint + " " if hint else "")
    if len(matches) > 1:
        return "", [], "use a unique assignment group name in cert_request_teams"

    group = matches.pop()
    tasks = {}
    deadline = time.monotonic() + task_wait
    while True:
        offset = 0
        while True:
            params = {"sysparm_query": "request_item=" + ritm + "^ORDERBYsys_id", "sysparm_fields": "sys_id",
                      "sysparm_limit": 100, "sysparm_offset": offset}
            status, rows = call("GET", "table/sc_task?" + urlencode(params))
            if status != 200:
                return group, list(tasks), "check read access to sc_task (HTTP %s)" % status
            for row in rows:
                if row.get("sys_id"):
                    tasks["table/sc_task/" + quote(row["sys_id"], safe="")] = None
            if len(rows) < params["sysparm_limit"]:
                break
            offset += len(rows)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return group, list(tasks), ""
        time.sleep(min(5, remaining))


def followup(call, request, bundle, bundle_location, csr_in_note, task_wait=120):
    number = request["number"]
    ritm = request["id"]
    item = "table/sc_req_item/" + quote(ritm, safe="")
    messages, notes = [], []
    changed = False
    team = request["team"]
    if team:
        group, tasks, why = assignment_targets(call, ritm, team, task_wait)
        failed = []
        if group:
            for path in [item] + tasks:
                status, result = call("PATCH", path + "?sysparm_fields=assignment_group", {"assignment_group": group})
                assigned = result.get("assignment_group") if isinstance(result, dict) else None
                if isinstance(assigned, dict):
                    assigned = assigned.get("value")
                if status in (200, 204) and (status == 204 or assigned == group):
                    changed = True
                else:
                    failed.append(path.split("/")[1])
        if why or failed:
            fix = why or "check the assignment_group write ACL on " + ", ".join(sorted(set(failed)))
            messages.append("INFO SA-CERTREQ-01: %s assignment to %s was incomplete. Fix: %s." % (number, team, fix))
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
                           task_wait=dict(type="int", default=120),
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
        except Exception as error:
            return getattr(error, "code", "unavailable"), []
        try:
            return status, json.loads(raw).get("result", [])
        except (ValueError, AttributeError):
            return status, []

    changed, messages = followup(call, params["request"], params["bundle"], params["bundle_location"],
                                 params["csr_in_note"], max(0, params["task_wait"]))
    module.exit_json(changed=changed, messages=messages)


if __name__ == "__main__":
    main()
