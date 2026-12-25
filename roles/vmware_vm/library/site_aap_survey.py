#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Replace the choices of one multiple-choice question in the survey of AAP job templates or workflow
job templates, through AAP's own API: the pick lists (vm_pick_refresh.yml) write what may be restarted
or deleted right now, so whoever launches the template picks from a current list. The address and login
come from the "Red Hat Ansible Automation Platform" credential's variables (plugins/module_utils/site_aap.py).
Standard library only. Never creates a template or a survey: a name that is not there is refused, never
guessed. A survey without the question gets it added (add_question, 1.118.3), after its own questions; the rest
of the survey is left as it is."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_aap_survey
short_description: Replace the choices of a multiple-choice survey question in AAP
description:
  - For each target, finds the job template or workflow job template (by name or ID), reads its survey
    (survey_spec), finds the question by its variable name, and replaces its choices. The other
    questions, and the question's own text and settings, are kept. A default that is no longer one of
    the choices is dropped.
  - The question must be Multiple choice (single select) or Multiple choice (multiple select);
    multiselect=true makes a single-select one multiple select. replace_text=true migrates an existing text or textarea question.
  - No choices at all - AAP needs at least one - writes empty_choice instead.
  - A survey that has no question of that variable (another job added a survey first) gets it added, when the target
    gives add_question (the question's text): Multiple choice (multiple select; single select with multiselect=false,
    1.123.0), required by default, after the survey's own questions, which are left as they are. A template with no survey at all is
    still refused.
  - In check mode it only reads, and says what it would change.
  - AAP's address and login come from the environment, as the "Red Hat Ansible Automation Platform"
    credential sets it (CONTROLLER_HOST, CONTROLLER_OAUTH_TOKEN or CONTROLLER_USERNAME and
    CONTROLLER_PASSWORD, CONTROLLER_VERIFY_SSL, or the AAP_* / TOWER_* names). Its user needs the Admin
    role on each template.
options:
  targets:
    description: "[{template: name or ID, kind: job, workflow or empty (either - a name both kinds have is refused),
      question: the variable name, choices: [text], multiselect: true, note: text, empty_choice: text, add_question: text, replace_text: false, required: true}].
      note goes at the end of the question's description, in brackets, replacing the note an earlier run put there.
      add_question: the question label when adding an absent question or migrating a text question.
      required controls whether an added or migrated question must be answered. optional skips a missing template.
      only_if_choices: change the question only while it has exactly these choices, otherwise skip it (1.186.0)."
    type: list
    elements: dict
    required: true
  ca_path: {description: A CA file for AAP's HTTPS certificate ("" = what the execution environment trusts)., type: str, default: ''}
  timeout: {description: Seconds per request., type: int, default: 30}
author: site automation
'''

RETURN = r'''
api: {description: The API path that answered., type: str, sample: api/controller/v2/}
problems: {description: AAP could not be reached or refused the login (then nothing was read or written)., type: list}
results:
  description: Each target - the template found, how many choices it has now, whether they changed, and why not when it failed.
  type: list
  sample: [{template: VM - restart picked VMs, kind: job, id: 52, question: vm_reboot_picks, choices: 3, changed: true, ok: true,
            added: false, error: "", warnings: []}]
'''

import copy
import re
from urllib.parse import quote

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_aap import Api, connection, error_text

NO_CREDENTIAL = ('No AAP connection: attach a credential of type "Red Hat Ansible Automation Platform" to this job template '
                 '(its AAP URL, and the user name and password - or a token - of an AAP user with the Admin role on the templates '
                 'whose survey it fills)')
KINDS = {"job": ("job_templates", "job template"), "workflow": ("workflow_job_templates", "workflow job template")}
CHOICE_TYPES = ("multiplechoice", "multiselect")
NOTE = re.compile(r"\s*\[pick list[^\[\]]*\]\s*$")


def _list(value):
    """A question's choices or default as a list: AAP keeps them as a list, or (older AAP) as text, one per line."""
    if isinstance(value, list):
        return [str(x) for x in value]
    return [x for x in str(value or "").split("\n") if x.strip()]


def _like(value, items):
    """items written the way value was: text one per line (older AAP), else a list."""
    return "\n".join(items) if isinstance(value, str) else list(items)


def set_choices(spec, question, choices, multiselect=True, note="", empty_choice="", add_question="", replace_text=False, required=True):
    """The survey with the question's choices replaced. Pure: no AAP, so it can be tested on its own.
    add_question: the question's text - a survey without the question gets it, after its own questions (they are kept
    as they are): Multiple choice (multiple select; 1.123.0: single select when multiselect is false), required; '' = refused,
    as before 1.118.3.
    -> (new survey, error text or '', [what changed]); the survey is unchanged when there is an error."""
    spec = copy.deepcopy(spec or {})
    qs = spec.get("spec") or []
    q = next((x for x in qs if isinstance(x, dict) and x.get("variable") == question), None)
    added = []
    if q is None and str(add_question or "").strip() and isinstance(spec.get("spec"), list):
        q = {"question_name": " ".join(str(add_question).split()), "question_description": "", "required": required,
             "type": "multiselect" if multiselect else "multiplechoice", "variable": question, "choices": [], "default": "", "min": None, "max": None,
             "new_question": True}
        spec["spec"].append(q)
        added = ["added the question %s" % question]
    if q is None:
        have = ", ".join(str(x.get("variable")) for x in qs if isinstance(x, dict)) or "none"
        return spec, "its survey has no question whose variable is %s (its questions: %s): add it (Survey > Add question)" % (question, have), []
    kind = str(q.get("type") or "")
    migrate_text = replace_text and kind in ("text", "textarea")
    if kind not in CHOICE_TYPES and not migrate_text:
        return spec, ("the question %s is a %s question: make it Multiple choice (multiple select), the job writes its choices"
                      % (question, kind or "?")), []
    out, seen = [], set()
    for c in choices or []:
        # Snapshot and SolarWinds node selections preserve internal whitespace.
        c = str(c).strip() if question in ("netapp_snapshot_picks", "sw_node_picked") else " ".join(str(c).split())
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    if not out and empty_choice:
        out = [" ".join(str(empty_choice).split())]
    if not out:
        if added:
            spec["spec"].pop()
        return spec, "nothing to offer, and no empty_choice: AAP needs at least one choice", []
    changes = list(added)
    keep_install_defaults = question == "vmware_cert_install_for" and not required
    if keep_install_defaults:
        # Keep a saved host filter as an offered choice, even if the latest inventory can't offer it.
        # The install check can then resolve it or fail instead of treating an empty filter as a search.
        defaults = _list(q.get("default"))
        if migrate_text:
            defaults = [target for line in defaults
                        for target in ([line] if " / " in line else re.split(r"[,;\s]+", line))
                        if target.strip()]
            if "default" in q:
                q["default"] = _like(q["default"], defaults)
        out.extend(d for d in dict.fromkeys(defaults) if d != empty_choice and d not in out)
    if migrate_text:
        q.update(type="multiselect" if multiselect else "multiplechoice",
                 question_name=add_question or q["question_name"], required=required,
                 choices=[], min=None, max=None)
        if not keep_install_defaults:
            q["default"] = ""
        changes.append("replaced text input with a pick list")
    elif multiselect and kind == "multiplechoice":
        q["type"] = "multiselect"
        changes.append("made multiple select")
    elif multiselect is False and kind == "multiselect":           # 1.123.0: one pick per run (NetApp - expand a volume)
        q["type"] = "multiplechoice"
        changes.append("made single select")
    if question in ("vmware_cert_request_for", "vmware_cert_install_for", "sw_node_picked") and q.get("required") != required:
        q["required"] = required
        changes.append("made required" if required else "made optional")
    old = q.get("choices")
    if _list(old) != out:
        q["choices"] = _like(old, out)
        changes.append("%d choice(s)" % len(out))
    if "default" in q:
        keep = [d for d in _list(q["default"]) if d in out and d != empty_choice]
        if question == "netapp_snapshot_picks":
            keep = []  # Each snapshot job needs an explicit selection.
        elif q["type"] == "multiplechoice":
            keep = keep[:1]
        new_default = _like(q["default"], keep)
        if new_default != q["default"]:
            q["default"] = new_default
            changes.append("default cleared" if not keep else "default kept to the choices still offered")
    if note:
        desc = NOTE.sub("", str(q.get("question_description") or ""))
        new_desc = ((desc + " ") if desc else "") + "[pick list %s]" % " ".join(str(note).split())
        if new_desc != q.get("question_description"):
            q["question_description"] = new_desc
            if not changes:
                changes.append("note")
    return spec, "", changes


def find(api, target, kind, optional=False):
    """(the template's record, its kind, why not)."""
    name = str(target).strip()
    kinds = [kind] if kind else ["job", "workflow"]
    found = []
    for k in kinds:
        path = KINDS[k][0]
        if name.isdigit():
            code, d = api.call("GET", "%s/%s/" % (path, name))
            hits = [d] if code == 200 else []
            if code not in (200, 404):
                return None, k, "%s %s could not be read (HTTP %d): %s" % (KINDS[k][1], name, code, error_text(d))
        else:
            code, d = api.call("GET", "%s/?name=%s" % (path, quote(name)))
            if code != 200:
                return None, k, "the %ss could not be read (HTTP %d): %s" % (KINDS[k][1], code, error_text(d))
            hits = d.get("results") or []
        found += [(h, k) for h in hits]
    what = " or ".join(KINDS[k][1] for k in kinds)
    if not found:
        if optional:
            return None, kind, ""
        return None, kind, "no %s %s that the AAP user can see: check the name, or give the user the Admin role on it" % (what, name)
    if len(found) > 1:
        both = ", ".join("%s %s" % (KINDS[k][1], h.get("id")) for h, k in found)
        return None, kind, ("%d templates are named %s (%s): name it by its ID, the number in its address in AAP, and say which kind "
                            "(kind: job or workflow)" % (len(found), name, both))
    rec, k = found[0]
    if ((rec.get("summary_fields") or {}).get("user_capabilities") or {}).get("edit") is False:
        return None, k, "the AAP user may not change %s %s: give it the Admin role on it" % (KINDS[k][1], rec.get("name", name))
    return rec, k, ""


def one(api, t, check_mode):
    r = {"template": str(t.get("template") or ""), "kind": str(t.get("kind") or ""), "id": None, "question": str(t.get("question") or ""),
         "choices": 0, "changed": False, "ok": False, "added": False, "error": "", "warnings": [], "changes": []}
    if r["kind"] and r["kind"] not in KINDS:
        r["error"] = "kind is %s: job, workflow, or empty for either" % r["kind"]
        return r
    if not r["template"] or not r["question"]:
        r["error"] = "a template and a question (its variable name) are needed"
        return r
    rec, kind, why = find(api, r["template"], r["kind"], t.get("optional") is True)
    r["kind"] = kind or r["kind"]
    if why:
        r["error"] = why
        return r
    if rec is None:
        r.update(ok=True, skipped=True)
        return r
    r["id"], r["template"] = rec.get("id"), rec.get("name") or r["template"]
    path = "%s/%s/survey_spec/" % (KINDS[kind][0], r["id"])
    code, spec = api.call("GET", path)
    if code != 200:
        r["error"] = "its survey could not be read (HTTP %d): %s" % (code, error_text(spec))
        return r
    if not (spec or {}).get("spec"):
        r["error"] = "it has no survey: add one (the template > Survey) with the question %s, Multiple choice (multiple select)" % r["question"]
        return r
    if t.get("only_if_choices"):                # 1.186.0: an older catalog list is renewed, a site's own list is left alone
        q = next((x for x in spec["spec"] if isinstance(x, dict) and x.get("variable") == r["question"]), None)
        if q is None or _list(q.get("choices")) != t["only_if_choices"]:
            r.update(ok=True, skipped=True)
            return r
    new, why, changes = set_choices(spec, r["question"], t.get("choices") or [], t.get("multiselect", True) is not False,
                                    t.get("note") or "", t.get("empty_choice") or "", t.get("add_question") or "",
                                    replace_text=t.get("replace_text") is True, required=t.get("required", True))
    if why:
        r["error"] = why
        return r
    q = next(x for x in new["spec"] if x.get("variable") == r["question"])
    r["choices"] = len(_list(q.get("choices")))
    if not rec.get("survey_enabled", True):
        r["warnings"].append("the survey of %s %s is turned off: turn it on (Survey > the switch), or the list is never asked"
                             % (KINDS[kind][1], r["template"]))
    r["changes"] = changes
    r["added"] = ("added the question %s" % r["question"]) in changes
    if changes and not check_mode:
        code, d = api.call("POST", path, new)
        if code not in (200, 201, 204):
            r["error"] = "AAP refused the new survey (HTTP %d): %s" % (code, error_text(d))
            return r
    r["changed"] = bool(changes)
    r["ok"] = True
    return r


def main():
    module = AnsibleModule(argument_spec=dict(targets=dict(type="list", elements="dict", required=True),
                                              ca_path=dict(type="str", default=""), timeout=dict(type="int", default=30)),
                           supports_check_mode=True)
    p = module.params
    api = Api(connection(), p["ca_path"], p["timeout"], ca_setting="vm_pick_aap_ca_path", no_credential=NO_CREDENTIAL)
    why = api.probe()
    if why:
        module.exit_json(changed=False, api=api.base, problems=[why], results=[])
    results = []
    for t in p["targets"]:
        try:
            results.append(one(api, t, module.check_mode))
        except Exception as e:                  # noqa: BLE001 - one template's surprise never stops the others
            results.append({"template": str(t.get("template") or ""), "kind": str(t.get("kind") or ""), "id": None,
                            "question": str(t.get("question") or ""), "choices": 0, "changed": False, "ok": False, "added": False,
                            "error": "unexpected answer from AAP: %s" % e, "warnings": [], "changes": []})
    module.exit_json(changed=any(r["changed"] for r in results), api=api.base, problems=[], results=results)


if __name__ == "__main__":
    main()
