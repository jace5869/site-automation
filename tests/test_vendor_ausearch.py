#!/usr/bin/env python3
"""1.160.1: every ausearch in the vendored ACT and in the repo's own playbooks/roles reads the audit log (--input-logs).
Without it, under pipelining ausearch reads its stdin (a pipe) and finds nothing (SA-FAPO-01)."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIRS = ("vendor/act/ansible", "playbooks", "roles")


def _ausearch_calls(text):
    """the ausearch commands in a YAML file: shell strings and argv lists (one entry per call)"""
    calls = []
    for m in re.finditer(r"argv:\s*\[([^\]]*)\]", text):
        if re.search(r"^\s*ausearch\b", m.group(1)):
            calls.append(m.group(1))
    for line in text.splitlines():
        code = line.split(" #", 1)[0]
        if "argv:" in code or code.lstrip().startswith("#") or "'hint'" in code or "hint:" in code:
            continue                         # a hint is a command for a person at a terminal (stdin a tty), not run here
        if re.search(r"(^|[\s\"'|;(&])ausearch\s+-", code) or re.search(r"^\s*-\s*\[\s*ausearch\s*,", code):
            calls.append(code)
    return calls


class VendoredAusearch(unittest.TestCase):
    def test_every_ausearch_reads_the_audit_log(self):
        seen, bad = 0, []
        for d in DIRS:
            for base, _dirs, files in os.walk(os.path.join(ROOT, d)):
                for f in files:
                    if not f.endswith((".yml", ".yaml", ".j2")):
                        continue
                    path = os.path.join(base, f)
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        for call in _ausearch_calls(fh.read()):
                            seen += 1
                            if "--input-logs" not in call:
                                bad.append("%s: %s" % (os.path.relpath(path, ROOT), call.strip()[:120]))
        self.assertGreater(seen, 1)
        self.assertEqual([], bad)

    def test_the_old_form_is_caught(self):
        self.assertEqual(1, len(_ausearch_calls('      - "ausearch -m FANOTIFY -ts {{ x | quote }} -i 2>&1 | tail -n 5"')))
        self.assertEqual(1, len(_ausearch_calls("        argv: [ausearch, -m, FANOTIFY, -ts, \"{{ x }}\", -i]")))
        self.assertEqual(1, len(_ausearch_calls("  loop:\n    - [ausearch, --message, FANOTIFY, --start, today]")))


if __name__ == "__main__":
    unittest.main()
