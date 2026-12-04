#!/usr/bin/env python3
"""No YAML mapping in the repo's playbooks, roles or AAP catalog has the same key twice. YAML keeps the last one
without a word: in 1.148.4 roles/check_stig/tasks/full_plan.yml got a second "vars:" on the include_role of the
checklist import's planner, which replaced the first - the planner got none of its settings and every STIG full scan
(Linux, Windows, the drift scan's new assets) stopped at "Set check_stig_stigman_api" (tests/stig/run_stig_full_scan_test.sh).
- the scan: every .yml / .yaml under playbooks/, roles/, aap/ read with a loader that refuses a repeated key (merge
  keys "<<" are allowed); full_plan.yml's include_role carries the planner's settings and _fp_win_eval in one vars.
Run: python3 tests/test_yaml_duplicate_keys.py"""
import os
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOPS = ("playbooks", "roles", "aap")


class _NoDupLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    seen = set()
    for knode, _ in node.value:
        if knode.tag.endswith(":merge"):       # a merge key (<<)
            continue
        key = loader.construct_object(knode, deep=deep)
        try:
            hash(key)
        except TypeError:
            continue
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, "duplicate key %r" % (key,), knode.start_mark)
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_NoDupLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)
_NoDupLoader.add_constructor("!vault", lambda loader, node: None)
_NoDupLoader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def duplicates(path):
    """The duplicate-key error of one file, or None (a file that is not plain YAML - a template - is left out)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    try:
        list(yaml.load_all(text, Loader=_NoDupLoader))
    except yaml.constructor.ConstructorError as e:
        if "duplicate key" in str(e):
            return str(e).replace("\n", " ")
    except yaml.YAMLError:
        return None
    return None


class DuplicateKeys(unittest.TestCase):
    def test_loader_refuses_a_repeated_key(self):
        with self.assertRaises(yaml.constructor.ConstructorError):
            yaml.load("- name: x\n  vars: {a: 1}\n  vars: {b: 2}\n", Loader=_NoDupLoader)
        self.assertEqual(yaml.load("a: &x {b: 1}\nc:\n  <<: *x\n  d: 2\n", Loader=_NoDupLoader)["c"], {"b": 1, "d": 2})

    def test_no_repeated_key_in_the_repo(self):
        bad = []
        for top in TOPS:
            for root, _, files in os.walk(os.path.join(REPO, top)):
                for f in sorted(files):
                    if f.endswith((".yml", ".yaml")):
                        err = duplicates(os.path.join(root, f))
                        if err:
                            bad.append("%s: %s" % (os.path.relpath(os.path.join(root, f), REPO), err[:200]))
        self.assertEqual(bad, [])

    def test_full_plan_hands_the_planner_its_settings(self):
        with open(os.path.join(REPO, "roles/check_stig/tasks/full_plan.yml"), encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)

        def walk(ts):
            for t in ts:
                if "block" in t:
                    yield from walk(t["block"])
                elif "ansible.builtin.include_role" in t:
                    yield t
        inc = [t for t in walk(tasks) if t["ansible.builtin.include_role"].get("tasks_from") == "plan.yml"]
        self.assertEqual(len(inc), 1)
        for k in ("stigman_ckl_import_src", "stigman_ckl_import_routes", "stigman_ckl_import_targets_only",
                  "stigman_ckl_import_sections_before", "_fp_win_eval"):
            self.assertIn(k, inc[0]["vars"])


if __name__ == "__main__":
    unittest.main()
