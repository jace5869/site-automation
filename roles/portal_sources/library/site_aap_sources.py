#!/usr/bin/python
"""Site portal - sources. Only this local job uses the AAP setup account."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re
import time
from urllib.parse import urlencode

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_aap import Api, ReadDeadline, connection


TYPES = {"vcenter": "VMware vCenter", "ontap": "NetApp ONTAP"}
ERRORS = {
    9: "The portal container gave no answer - run Site portal - deploy.",
    10: "Credential type missing or wrong for this kind - see aap/credential_types/README.md.",
    11: "The setup login may not create a credential or start job 2 - give it organization admin.",
    12: "Test is old or does not match - test again, then Add.",
    13: "Name is outside the allowed domains - use a DNS name in an allowed domain.",
    14: "This login cannot be stored from here - create the credential in AAP and pick it.",
}


def has_marker(value):
    return isinstance(value, str) and any(marker in value for marker in ("{{", "{%", "{#"))


class Refused(Exception):
    pass


def failure(p, code):
    return dict(op=p["op"], ok=False, code="SA-SRC-%02d" % code, text=ERRORS[code], kind=p["kind"],
                name=p["name"], cred_id=p["cred_id"], cred_name="", user="", version="", uuid="", checks=[])


def rows(api, path, **filters):
    """Page locally. Never follow a URL supplied in a response."""
    page = 1
    while True:
        status, data = api.call("GET", path + "?" + urlencode(dict(filters, page_size=200, page=page)))
        if status != 200 or not isinstance(data.get("results"), list):
            raise Refused(11)
        yield from data["results"]
        if not data.get("next"):
            break
        page += 1


def inventory(api):
    types = list(rows(api, "credential_types/"))
    ids, logins = {}, []
    for kind, name in list(TYPES.items()) + [("machine", "Machine")]:
        found = [t["id"] for t in types if t["name"] == name]
        if len(found) != 1:
            continue
        ids[kind] = found[0]
        if kind != "machine":
            for c in rows(api, "credentials/", credential_type=found[0]):
                if c["credential_type"] == found[0] and not has_marker(c["name"]):
                    user = c["inputs"].get("username", "")
                    logins.append(dict(id=c["id"], name=c["name"], kind=kind, user="" if has_marker(user) else user))
    return ids, logins


def create(api, p, org, type_id):
    name = "Site portal source - %s %s - %d" % (p["kind"], p["name"], p["job"])
    inputs = dict(username=p["new_user"], password=p["src_new_password"])
    if p["kind"] == "vcenter":
        inputs["host"] = p["name"]
    body = dict(name=name, organization=org, credential_type=type_id, inputs=inputs,
                description="Made by Site portal - sources (job %d) for %s" % (p["job"], p["by"]))
    status, data = api.call("POST", "credentials/", body)
    if status != 201 or type(data.get("id")) is not int or data["id"] <= 0:
        raise Refused(11)
    return dict(id=data["id"], name=name, kind=p["kind"], user=p["new_user"])


def wait(api, job, expected, extra, deadline):
    path = "jobs/%d/" % job
    attached = list(rows(api, path + "credentials/"))
    if sorted((c["id"], c["credential_type"]) for c in attached) != sorted(expected):
        raise Refused(11)
    while True:
        status, data = api.call("GET", path)
        if status != 200:
            raise Refused(9)
        if data.get("status") == "successful":
            answer = data["artifacts"]["portal_sources"]
            if answer.get("op") != extra["src_op"] or type(answer.get("ok")) is not bool:
                raise Refused(9)
            if answer["ok"] and any(answer.get(k) != extra["src_" + k] for k in ("kind", "name", "cred_id")):
                raise Refused(9)
            result = {k: answer.get(k, "") for k in ("op", "ok", "code", "text", "kind", "name", "cred_id",
                                                     "cred_name", "user", "version", "uuid")}
            result["checks"] = [{k: c[k] for k in ("id", "ok", "code")} for c in answer.get("checks", [])]
            if any(not isinstance(result[k], str) for k in result if k not in ("ok", "cred_id", "checks")):
                raise Refused(9)
            deadline.remaining()
            return result
        if data.get("status") not in ("new", "pending", "waiting", "running"):
            raise Refused(9)
        time.sleep(min(2, deadline.remaining()))


def launch(api, template, p, types, logins, picked):
    path = "job_templates/%d/" % template["id"]
    machine = list(rows(api, path + "credentials/"))
    if len(machine) != 1 or machine[0]["credential_type"] != types.get("machine"):
        raise Refused(11)
    expected = [(machine[0]["id"], types["machine"])]
    if picked:
        expected.append((picked["id"], types[p["kind"]]))
    extra = dict(src_op=p["op"], src_kind=p["kind"], src_name=p["name"], src_cred_id=picked["id"] if picked else 0,
                 src_cred_name=picked["name"] if picked else "", src_by=p["by"], src_logins=logins)
    status, data = api.call("POST", path + "launch/", dict(credentials=[i for i, _ in expected], extra_vars=extra))
    if status not in (200, 201, 202):
        raise Refused(11)
    job = int(data.get("job") or data["id"])
    try:
        if data.get("ignored_fields"):
            raise Refused(11)
        deadline = ReadDeadline(300)
        return deadline.run(wait, api, job, expected, extra, deadline)
    except Exception as exc:
        # A queued job must not apply the request later. A late answer cannot turn a timeout into success.
        api.call("POST", "jobs/%d/cancel/" % job, {})
        raise Refused(11 if isinstance(exc, Refused) and exc.args == (11,) else 9) from None


def run(api, p):
    if any(has_marker(value) for value in p.values()):
        return failure(dict(p, op="", kind="", name=""), 14)
    created = None
    try:
        op, kind = p["op"], p["kind"]
        if op != "logins":
            if kind not in TYPES:
                raise Refused(10)
            host = p["name"].lower()
            p["name"] = host = host[:-1] if host.endswith(".") else host
            if (not 1 <= len(host) <= 253 or "." not in host or re.fullmatch(r"[0-9.]+", host) or
                    not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in host.split("."))):
                raise Refused(13)
        status, parent = api.call("GET", "jobs/%d/" % p["job"])
        if status != 200 or not parent.get("organization") or not parent.get("project"):
            raise Refused(11)
        org = parent["organization"]
        templates = [t for t in rows(api, "job_templates/", organization=org, name="Site portal - source login")
                     if t["name"] == "Site portal - source login" and t["organization"] == org and t["project"] == parent["project"] and
                     t["playbook"].split("/")[-1] == "site_portal_source_login.yml"]
        if len(templates) != 1 or not all(templates[0].get(k) for k in ("ask_variables_on_launch", "ask_credential_on_launch")):
            raise Refused(11)
        types, logins = inventory(api)
        picked = None
        if op in ("test", "add", "again"):
            if kind not in types:
                raise Refused(10)
            if p["cred_id"]:
                picked = next((c for c in logins if c["id"] == p["cred_id"] and c["kind"] == kind), None)
                if not picked:
                    raise Refused(10)
            elif op == "test" and p["new_user"] and p["src_new_password"]:
                created = picked = create(api, p, org, types[kind])
            else:
                raise Refused(12)
        result = launch(api, templates[0], p, types, logins, picked)
    except Refused as exc:
        result = failure(p, exc.args[0])
    except Exception:
        result = failure(p, 11)
    if created and not result["ok"]:
        status, _ = api.call("DELETE", "credentials/%d/" % created["id"])
        if status not in (204, 404):
            return failure(p, 11)
    return result


def main():
    module = AnsibleModule(argument_spec=dict(
        op=dict(required=True, choices=["test", "add", "again", "remove", "logins"]),
        kind=dict(default=""), name=dict(default=""), cred_id=dict(type="int", default=0),
        new_user=dict(default=""), src_new_password=dict(default="", no_log=True),
        by=dict(required=True), job=dict(type="int", required=True), ca_path=dict(default="")))
    p = module.params
    try:
        api = Api(connection(), ca_path=p["ca_path"])
        result = failure(p, 11) if api.probe() else run(api, p)
    except Exception:
        result = failure(p, 11)
    module.exit_json(changed=result["ok"] and (p["op"] in ("add", "again", "remove") or
                                              (p["op"] == "test" and not p["cred_id"])), portal_sources=result)


if __name__ == "__main__":
    main()
