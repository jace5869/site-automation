#!/usr/bin/python
"""Configure the optional VM pickup through the AAP gateway. Never emit response bodies."""
import hashlib
import json
import re
import time
from urllib.parse import urlencode, urlsplit

import yaml

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_aap import Api, connection

PICKUP = "VM - pick up deploy tickets"
RULEBOOK = "vm_deploy_servicenow.yml"


def reference(value):
    if isinstance(value, dict):
        return value.get("id")
    if isinstance(value, list):
        return [reference(item) for item in value]
    return value


def field(row, key):
    # Detail serializers can return a nested reference instead of the writable ID.
    if key in ("credential_id", "eda_credential_id"):
        for alias in (key, key[:-3], "eda_credential_id", "eda_credential", "credential_id", "credential"):
            if alias in row:
                return reference(row[alias])
    if key == "source_mappings":
        value = row.get(key)
        try:
            return yaml.safe_dump(yaml.safe_load(value)) if isinstance(value, str) else None
        except yaml.YAMLError:
            return None
    if key == "extra_var":
        value = row.get(key)
        try:
            return json.dumps(json.loads(value) if isinstance(value, str) else value, sort_keys=True)
        except ValueError:
            return value
    return reference(row.get(key, row.get(key[:-3]) if key.endswith("_id") else None))


class Setup:
    def __init__(self, api, params, check):
        self.api, self.p, self.check = api, params, check
        self.report = []
        self.changed = False
        self.pending = False

    def request(self, path, method="GET", body=None, controller=False):
        call = self.api.call if controller else self.api.eda
        code, data = call(method, path, body)
        if code not in (200, 201, 202, 204) or not isinstance(data, dict):
            raise RuntimeError("SA-EDA-01: %s %s failed (HTTP %s). Check gateway access and API fields."
                               % (method, path.split("?")[0], code))
        if method != "GET":
            self.changed = True
        return data

    def named(self, kind, name, controller=False, org=None, credential=False, project=None):
        rows = []
        for page in range(1, 101):
            query = urlencode(dict(name=name, page=page, page_size=100))
            data = self.request(kind + "/?" + query, controller=controller)
            if not isinstance(data.get("results"), list):
                raise RuntimeError("SA-EDA-01: unexpected list response for " + kind)
            rows.extend(r for r in data["results"] if r.get("name") == name)
            if not data.get("next"):
                break
        else:
            raise RuntimeError("SA-EDA-01: too many pages for " + kind)
        if org is not None:
            local = [r for r in rows if field(r, "organization_id") == org]
            if local or not credential:
                rows = local
        if project is not None:
            rows = [r for r in rows if field(r, "project_id") == project]
        if credential and len(rows) != 1:
            raise RuntimeError("SA-EDA-02: missing or ambiguous EDA credential named " + name)
        if len(rows) > 1:
            raise RuntimeError("SA-EDA-01: ambiguous name in " + kind)
        return rows[0] if rows else {}

    def pickup(self):
        org = self.named("organizations", self.p["organization"], controller=True)
        if not org:
            raise RuntimeError("SA-EDA-03: check the Controller organization.")
        job = self.named("job_templates", PICKUP, controller=True, org=org["id"])
        if not job or job.get("playbook") != "playbooks/vm_deploy_poll.yml":
            raise RuntimeError("SA-EDA-03: run AAP - set up job templates for the pickup.")
        if job.get("allow_simultaneous") is not False:
            raise RuntimeError("SA-EDA-05: turn off Concurrent jobs on " + PICKUP)
        survey = self.request("job_templates/%d/survey_spec/" % job["id"], controller=True)
        if not job.get("survey_enabled") or not any(
                q.get("variable") == "vm_deploy_poll_ticket" and q.get("type") == "text" and not q.get("required")
                for q in survey.get("spec", [])):
            raise RuntimeError("SA-EDA-03: add and enable the optional pickup ticket survey.")
        src = self.request("projects/%d/" % job["project"], controller=True)
        url = src.get("scm_url", "")
        parsed = urlsplit(url)
        if (src.get("scm_type") != "git" or not url or parsed.password or parsed.query or parsed.fragment
                or (parsed.scheme in ("https", "http") and parsed.username)):
            raise RuntimeError("SA-EDA-03: use a Git project with a credential-free URL.")
        return dict(url=url, scm_branch=src.get("scm_branch") or "")

    @staticmethod
    def verify(kind, row, settings):
        missing = [key for key, value in settings.items() if field(row, key) != value]
        if missing:
            raise RuntimeError("SA-EDA-01: verify %s after write. Unexpected fields: %s." % (kind, ", ".join(missing)))

    def ensure(self, kind, name, **settings):
        old = self.named(kind, name, org=self.org_id)
        if not old:
            self.report.append(("Would create " if self.check else "Create ") + kind + " / " + name)
            if self.check:
                return {}
            created = self.request(kind + "/", "POST", dict(settings, name=name, organization_id=self.org_id))
            # Some create responses carry only an ID. Verify references before using them downstream.
            row = self.request("%s/%d/" % (kind, created["id"]))
            self.verify(kind, row, settings)
            return row
        path = "%s/%d/" % (kind, old["id"])
        row = self.request(path)
        diff = {k: v for k, v in settings.items() if field(row, k) != v}
        if diff:
            line = "%s / %s differs in %s" % (kind, name, ", ".join(sorted(diff)))
            if kind == "activations":
                self.report.append(line + ". Review, delete the activation manually and rerun to replace it.")
            elif self.p["overwrite"]:
                self.report.append(line + (" (would update)" if self.check else " (update)"))
                if not self.check:
                    self.request(path, "PATCH", diff)
                    row = self.request(path)
                    self.verify(kind, row, settings)
            else:
                self.pending = True
                self.report.append(line + ". Review before setting aap_eda_overwrite: true.")
        else:
            self.report.append(kind + " / " + name + " matches")
        return row

    def rulebook(self, project):
        if not project:
            return None
        for attempt in range(1 if self.check else 16):
            if attempt:
                time.sleep(2)
            book = self.named("rulebooks", RULEBOOK, project=project["id"])
            if book:
                if "rulebook_content" not in book:
                    book = self.request("rulebooks/%d/" % book["id"])
                if not book.get("rulebook_content"):
                    raise RuntimeError("SA-EDA-04: check the imported rulebook content.")
                return book
        text = "SA-EDA-04: sync the EDA project and rerun setup when " + RULEBOOK + " is imported."
        if self.check:
            self.report.append(text)
            return None
        raise RuntimeError(text)

    def run(self):
        p = self.p
        if (not all(p[k].strip() for k in ("organization", "project", "stream", "de_name", "activation"))
                or not re.fullmatch(r"[\w.-]+(?::\d+)?/[\w./:@-]+", p["de_image"])
                or not p["tables"] or not all(re.fullmatch(r"[a-z][a-z0-9_]*", t) for t in p["tables"])):
            raise RuntimeError("SA-EDA-01: set object names, enclave registry/image and table names.")
        source = self.pickup()
        self.org_id = self.named("organizations", p["organization"]).get("id")
        if not self.org_id:
            raise RuntimeError("SA-EDA-01: check EDA organization access.")
        ids = {}
        for role, expected in (("stream", "external"), ("controller", "Red Hat Ansible Automation Platform"),
                               ("git", "Source Control"), ("registry", "Container Registry")):
            name = p[role + "_credential"].strip()
            if not name and role in ("stream", "controller"):
                raise RuntimeError("SA-EDA-02: set the " + role + " credential name.")
            ids[role] = None
            if name:
                cred = self.named("eda-credentials", name, org=self.org_id, credential=True)
                key = "kind" if role == "stream" else "name"
                if key not in (cred.get("credential_type") or {}):
                    cred = self.request("eda-credentials/%d/" % cred["id"])
                if (cred.get("credential_type") or {}).get(key) != expected:
                    raise RuntimeError("SA-EDA-02: credential %s requires type %s." % (name, expected))
                ids[role] = cred["id"]

        project = self.ensure("projects", p["project"], credential_id=ids["git"], **source)
        de = self.ensure("decision-environments", p["de_name"], image_url=p["de_image"], credential_id=ids["registry"])
        stream = self.ensure("event-streams", p["stream"], eda_credential_id=ids["stream"])
        if stream:
            url = urlsplit(stream.get("url") or "")
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise RuntimeError("SA-EDA-01: check the HTTPS event stream URL in EDA.")
            self.report.append("Event stream URL " + url.geturl())
        if self.pending:
            self.report.append("Activation deferred until the differences above are resolved.")
            return
        book = self.rulebook(project)
        mappings = ""
        if book and stream:
            mappings = yaml.safe_dump([dict(source_name="ServiceNow", event_stream_id=stream["id"],
                                            event_stream_name=stream["name"],
                                            rulebook_hash=hashlib.sha256(book["rulebook_content"].encode()).hexdigest())])
        variables = dict(vm_deploy_eda_template=PICKUP, vm_deploy_eda_organization=p["organization"],
                         vm_deploy_eda_tables=p["tables"])
        self.ensure("activations", p["activation"], rulebook_id=book and book["id"], decision_environment_id=de.get("id"),
                    source_mappings=mappings, eda_credentials=[ids["controller"]],
                    extra_var=json.dumps(variables, sort_keys=True), is_enabled=p["activation_enabled"])


def main():
    spec = {key: dict(type="str", required=True) for key in (
        "organization", "project", "de_name", "de_image", "activation", "stream", "ca_path",
        "controller_credential", "stream_credential", "git_credential", "registry_credential")}
    module = AnsibleModule(argument_spec=dict(spec, tables=dict(type="list", elements="str", required=True),
                                              activation_enabled=dict(type="bool", default=False),
                                              overwrite=dict(type="bool", default=False)), supports_check_mode=True)
    setup = None
    try:
        api = Api(connection(), ca_path=module.params["ca_path"])
        if api.probe():
            raise RuntimeError("SA-EDA-01: check the setup job's AAP credential, gateway and CA.")
        setup = Setup(api, module.params, module.check_mode)
        setup.run()
    except Exception as exc:
        # Never pass through gateway bodies, exception details, credentials or SCM URLs.
        msg = str(exc) if isinstance(exc, RuntimeError) and str(exc).startswith("SA-EDA-") else "SA-EDA-01: check gateway responses and settings."
        module.fail_json(msg=msg, changed=bool(setup and setup.changed), report=setup.report if setup else [])
    module.exit_json(changed=setup.changed, report=setup.report)


if __name__ == "__main__":
    main()
