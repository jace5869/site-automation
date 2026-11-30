#!/usr/bin/env python3
"""1.146.1 regression test: dict producers in roles/ (set out = {}) must return a real dict,
not a string from bare {{ out }}. Covers roles/site_act/tasks/evidence_many.yml (ACT-off and
question-by-question paths), roles/check_stig/tasks/answer_keys_act.yml (_ak_act), and scans
all of roles/ for any remaining bare {{ out }} dict producer.
Run: python3 tests/test_answer_keys_act_dict_1461.py"""
import glob
import os
import re
import sys
import tempfile
import unittest

import yaml

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("ANSIBLE_LOCAL_TEMP", os.path.join(os.environ.get("TMPDIR") or tempfile.gettempdir(), "ansible-tmp-1461"))
os.environ.setdefault("ANSIBLE_FILTER_PLUGINS", os.path.join(REPO, "plugins", "filter"))

from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.template import Templar  # noqa: E402

try:
    from ansible.template import trust_as_template  # noqa: E402
except ImportError:
    def trust_as_template(value):
        return value


def _load_set_fact(rel_path, task_name, fact_name):
    with open(os.path.join(REPO, rel_path)) as fh:
        tasks = yaml.safe_load(fh)
    for task in tasks:
        if isinstance(task, dict) and task.get("name") == task_name:
            sf = task.get("ansible.builtin.set_fact") or task.get("set_fact") or {}
            if fact_name in sf:
                return sf[fact_name]
    raise AssertionError(f"{fact_name!r} not found in {rel_path} task {task_name!r}")


def _render(tmpl_str, variables):
    templar = Templar(loader=DataLoader(), variables=variables)
    return templar.template(trust_as_template(tmpl_str))


class TestAnswerKeysActDict1461(unittest.TestCase):
    def test_evidence_many_act_off_returns_dict(self):
        tmpl = _load_set_fact(
            "roles/site_act/tasks/evidence_many.yml",
            "ACT | what ACT said - nothing, it is off (site_act_enabled false)",
            "_em_answers",
        )
        res = _render(tmpl, {
            "_em_questions": [
                {"key": "r0", "items": [{"id": "V-100001"}], "evidence": "check text", "task": "draft"},
                {"key": "r1", "items": [{"id": "V-100002"}], "evidence": "check text 2", "task": "draft"},
            ],
        })
        self.assertIsInstance(res, dict, f"_em_answers (ACT off) must be a dict, got {type(res).__name__}")
        self.assertEqual(res.get("r0"), {
            "ran": False,
            "raw": "",
            "reason": "ACT is off (site_act_enabled false).",
            "model": "",
        })
        self.assertIn("r1", res)

        # Feed directly into answer_keys_act.yml (_ak_act), where .get('r0') previously crashed
        ak_tmpl = _load_set_fact(
            "roles/check_stig/tasks/answer_keys_act.yml",
            "Answer keys | ACT's drafts, rule by rule",
            "_ak_act",
        )
        ak_res = _render(ak_tmpl, {
            "_em_answers": res,
            "_ea_off": True,
            "answer_keys_values": {},
            "_ak_for_act": [
                {"v": "V-100001", "sv": "SV-100001r1_rule", "check_text": "Check SITEA policy"},
            ],
        })
        self.assertIsInstance(ak_res, dict, f"_ak_act must be a dict, got {type(ak_res).__name__}")
        self.assertEqual(ak_res.get("V-100001")["why"], "is off (site_act_enabled false)")
        self.assertEqual(ak_res.get("V-100001")["code"], "")

    def test_evidence_many_question_path_returns_dict(self):
        tmpl = _load_set_fact(
            "roles/site_act/tasks/evidence_many.yml",
            "ACT | what ACT said, question by question",
            "_em_answers",
        )
        res = _render(tmpl, {
            "_em_questions": [
                {"key": "r0", "items": [{"id": "V-100001"}]},
                {"key": "r1", "items": [{"id": "V-100002"}]},
            ],
            "_ea_ask": {
                "questions": [
                    {
                        "ran": True,
                        "summary": "```powershell\n$Status = 'NotAFinding'\n```",
                        "reason": "",
                        "model": "worker-model",
                        "tier": "worker",
                    },
                    {
                        "ran": False,
                        "summary": "",
                        "reason": "timeout",
                        "model": "",
                    },
                ],
            },
        })
        self.assertIsInstance(res, dict, f"_em_answers (question path) must be a dict, got {type(res).__name__}")
        r0 = res.get("r0")
        self.assertIsInstance(r0, dict)
        self.assertTrue(r0["ran"])
        self.assertIn("$Status = 'NotAFinding'", r0["raw"])
        self.assertEqual(r0["model"], "worker-model")
        self.assertEqual(r0["tier"], "worker")
        r1 = res.get("r1")
        self.assertIsInstance(r1, dict)
        self.assertFalse(r1["ran"])
        self.assertNotIn("tier", r1)

        ak_tmpl = _load_set_fact(
            "roles/check_stig/tasks/answer_keys_act.yml",
            "Answer keys | ACT's drafts, rule by rule",
            "_ak_act",
        )
        ak_res = _render(ak_tmpl, {
            "_em_answers": res,
            "_ea_off": False,
            "answer_keys_values": {},
            "_ak_for_act": [
                {"v": "V-100001", "sv": "SV-100001r1_rule"},
                {"v": "V-100002", "sv": "SV-100002r1_rule"},
            ],
        })
        self.assertIsInstance(ak_res, dict)
        self.assertIn("$Status = 'NotAFinding'", ak_res.get("V-100001")["code"])
        self.assertIn("timeout", ak_res.get("V-100002")["why"])

    def test_no_remaining_bare_out_dict_producers_in_roles(self):
        pat = re.compile(r"set\s+out\s*=\s*\{\}")
        offenders = []
        for path in sorted(glob.glob(os.path.join(REPO, "roles", "**", "*.yml"), recursive=True)):
            rel = os.path.relpath(path, REPO).replace(os.sep, "/")
            with open(path) as fh:
                txt = fh.read()
            for m in pat.finditer(txt):
                tail = txt[m.start():m.start() + 2000]
                om = re.search(r"\{\{[^}]+\}\}", tail)
                if om and om.group(0).strip() == "{{ out }}":
                    line_no = txt[:m.start()].count("\n") + 1
                    offenders.append(f"{rel}:{line_no}")
        self.assertEqual(
            offenders,
            [],
            f"Found remaining bare '{{{{ out }}}}' dict producers in roles/: {offenders}",
        )


if __name__ == "__main__":
    unittest.main()
