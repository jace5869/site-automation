#!/usr/bin/env python3
"""Tests for 1.191.0: Ask ACT NDJSON card parser fuzz (server + client JS), command safety tagger,
ESXi certificate expiry command fix, and deterministic finding -> job button table.
Never executes any command text. Placeholders only.
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
FILES = REPO / "roles" / "site_portal_stack" / "files"
for _p in (str(FILES), str(REPO / "plugins" / "filter"), str(REPO / "plugins" / "module_utils")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ask_act  # noqa: E402

HOST1 = "web01.corp.example.mil"
HOST2 = "app02.corp.example.mil"


class AskCards1910(unittest.TestCase):
    def test_valid_ndjson_cards_and_context_filters(self):
        raw = "\n".join([
            json.dumps({"kind": "summary", "text": "2 issues found.", "rows": [1, 2, 999, -1, True]}),
            json.dumps({"kind": "bogus_kind", "text": "ignored"}),
            json.dumps({
                "kind": "item", "level": "super_critical", "title": "<b>Disk full</b>",
                "hosts": [HOST1, "ghost99.corp.example.mil", "app02"],
                "problem": "<script>alert(1)</script> /var at 98%",
                "do": "Trim journal and check old files.",
                "commands": [
                    {"label": "Files deleted but still open", "cmd": "lsof +L1", "os": "RHEL", "changes": True},
                    {"label": "Check journal", "cmd": "journalctl --vacuum-size=200M", "os": "RHEL", "changes": False},
                ],
                "finding_kind": "disk_full",
                "url": "https://evil.example/run",
                "rows": [1, 2, 50],
                "sections": ["S:logs", "S:evil"],
            }),
            json.dumps({"kind": "group", "level": "warning", "title": "ESXi cert",
                        "hosts": [HOST1],
                        "commands": [{"label": "Expiry", "cmd": "Get-VMHost web01 | Get-View | Out-Null; (Get-VMHost web01 | Get-View).Config.Certificate.Length", "os": "PowerCLI"}],
                        "finding_kind": "unknown_kind_xyz"}),
            json.dumps({"kind": "compare", "title": "Before/After", "columns": ["Host", "Used %"], "rows_data": [["web01", "98%"]]}),
            json.dumps({"kind": "note", "text": "Some data was skipped."}),
            json.dumps({"kind": "done"}),
        ])
        doc = ask_act.parse_answer_cards(
            raw, valid_rows=5, valid_sections={"S:logs"}, valid_hosts={HOST1, HOST2},
            job_resolver=lambda fk, hs: {"label": "Open Clean up", "url": "/portal/actions/disk_cleanup?target=" + hs[0], "approval": True, "note": "Opens the Run form, never starts the job."} if fk == "disk_full" else None,
        )
        self.assertEqual(doc["format"], "cards")
        # summary + item + group + compare + note (bogus_kind and done dropped)
        self.assertEqual([b["kind"] for b in doc["blocks"]], ["summary", "item", "group", "compare", "note"])
        # Rows validated
        self.assertEqual(doc["blocks"][0]["rows"], [1, 2])
        item = doc["blocks"][1]
        # Invalid level normalized to info
        self.assertEqual(item["level"], "info")
        # Hallucinated host dropped; short name canonicalized
        self.assertEqual(item["hosts"], [HOST1, HOST2])
        self.assertEqual(item["rows"], [1, 2])
        self.assertEqual(item["sections"], ["S:logs"])
        # Model-supplied URL never preserved; resolver wins
        self.assertNotIn("evil.example", json.dumps(item))
        self.assertEqual(item["job"]["url"], "/portal/actions/disk_cleanup?target=" + HOST1)
        # Server-side command safety check overrides model's 'changes' flag!
        self.assertFalse(item["commands"][0]["changes"])  # lsof +L1 is read-only
        self.assertTrue(item["commands"][1]["changes"])   # journalctl --vacuum-size mutates host
        # ESXi cert expiry broken command normalized
        self.assertEqual(
            doc["blocks"][2]["commands"][0]["cmd"],
            "Get-VIMachineCertificate -VMHost web01 | Select-Object Subject,NotAfter",
        )
        self.assertTrue(doc["blocks"][2]["no_job"])
        self.assertIsNone(doc["blocks"][2]["job"])

    def test_fuzz_plain_fallback_huge_and_partial(self):
        cases = [
            "",
            "Plain prose answer without JSON.\n\n- First item\n- Second item",
            '{"kind": "item", "title": "truncated...',
            '{"kind": "unknown_only", "text": "nope"}\n{"kind": "done"}',
            "not json\n" * 20,
            '["array", "not", "object"]',
            '{"kind": "item", "title": ""}',
        ]
        for raw in cases:
            doc = ask_act.parse_answer_cards(raw, valid_rows=3, valid_hosts={HOST1})
            self.assertEqual(doc["format"], "plain", repr(raw[:40]))
            self.assertEqual(doc["plain_reason"], "Shown as plain text")

        # Partial trailing line after valid card still renders valid card
        partial = json.dumps({"kind": "summary", "text": "Partial OK"}) + '\n{"kind":"item","title":"cut'
        doc_p = ask_act.parse_answer_cards(partial, valid_rows=2, valid_hosts={HOST1})
        self.assertEqual(doc_p["format"], "cards")
        self.assertEqual(len(doc_p["blocks"]), 1)

        # Huge inputs capped strictly
        huge = "\n".join(
            [json.dumps({"kind": "item", "level": "warning", "title": "T" * 1000, "problem": "P" * 2000,
                         "hosts": [HOST1] * 200, "rows": list(range(1, 500)),
                         "commands": [{"cmd": "echo " + "x" * 1000}] * 20}) for _ in range(50)]
        )
        doc_h = ask_act.parse_answer_cards(huge, valid_rows=300, valid_hosts={HOST1})
        self.assertLessEqual(len(doc_h["blocks"]), 20)
        b0 = doc_h["blocks"][0]
        self.assertLessEqual(len(b0["title"]), 180)
        self.assertLessEqual(len(b0["problem"]), 600)
        self.assertLessEqual(len(b0["commands"]), 4)
        self.assertLessEqual(len(b0["commands"][0]["cmd"]), 500)
        self.assertLessEqual(len(b0["rows"]), 100)

    def test_command_changes_host_conservative(self):
        mutating = [
            "systemctl restart chronyd",
            "chronyc makestep",
            "dnf install sysstat",
            "dnf clean all",
            "journalctl --vacuum-size=200M",
            "rm -rf /var/tmp/old",
            "volume modify -vserver svm1 -volume vol1 -size +500g",
            "snapmirror resync -destination-path svm2:vol2",
            "Set-VMHost -VMHost esx01 -State Maintenance",
            "Restart-Service W32Time",
            "echo hi > /etc/motd",
            "find /tmp -type f -mtime +7 -delete",
        ]
        readonly = [
            "lsof +L1",
            "chronyc tracking",
            "df -h /var",
            "systemctl status chronyd",
            "Get-VIMachineCertificate -VMHost esx01 | Select-Object Subject,NotAfter",
            "journalctl -u chronyd -n 50 2>/dev/null",
        ]
        for cmd in mutating:
            self.assertTrue(ask_act.command_changes_host(cmd), "expected changes=True for %r" % cmd)
        for cmd in readonly:
            self.assertFalse(ask_act.command_changes_host(cmd), "expected changes=False for %r" % cmd)

    def test_resolve_job_button_catalogue_only_and_safe(self):
        portal = SimpleNamespace(actions={
            "disk_cleanup": {"title": "Clean up", "aap": {"type": "workflow", "name": "Disk - clean up (approved)"}, "approval": True, "vars": {"target": {}}},
            "vm_snap_wf": {"title": "VM snapshot cleanup (with approval)", "aap": {"type": "workflow", "name": "VM snapshot cleanup (with approval)"}, "approval": True, "vars": {}},
        })
        cfg = SimpleNamespace(path="/portal/")
        # Allowed runner gets prefilled confirm link
        btn = ask_act.resolve_job_button("disk_full", [HOST1], portal, cfg, "u", lambda c, u, a, m: m == "run")
        self.assertIsNotNone(btn)
        self.assertEqual(btn["label"], "Open Clean up")
        self.assertIn("/portal/actions/disk_cleanup?target=" + HOST1, btn["url"])
        self.assertEqual(btn["note"], "Opens the Run form, never starts the job.")
        # Denied runner gets None
        self.assertIsNone(ask_act.resolve_job_button("disk_full", [HOST1], portal, cfg, "u", lambda *a: False))
        # Snapshot always resolves to approval workflow, never bare template
        snap_btn = ask_act.resolve_job_button("vm_snapshot", [], portal, cfg, "u", lambda *a: True)
        self.assertEqual(snap_btn["template"], "VM snapshot cleanup (with approval)")
        # Unknown finding kind -> None
        self.assertIsNone(ask_act.resolve_job_button("not_a_real_kind", [], portal, cfg, "u", lambda *a: True))

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_client_js_card_validator_fuzz(self):
        js = (FILES / "static" / "ask-act.js").read_text(encoding="utf-8")
        snippet = js[js.index("  const CARD_KINDS ="):js.index("  let markBarEl = null;")]
        script = (
            'const assert = require("assert").strict;\n'
            'const config = {base: "/portal/"};\n'
            + snippet + "\n"
            + """
const res1 = validateClientCards("", {format:"cards", blocks:[
  {kind:"bogus", title:"x"},
  {kind:"item", level:"evil", title:"<img src=x onerror=alert(1)>", hosts:["web01.corp.example.mil","bad.example"],
   problem:"<script>alert(1)</script>", do:"check", rows:[1,99,-1,"2"],
   commands:[{label:"read", cmd:"lsof +L1", os:"RHEL", changes:false},{label:"mod", cmd:"chronyc makestep", changes:true}],
   job:{label:"Open evil", url:"javascript:alert(1)"}},
]}, 5, ["web01.corp.example.mil"]);
assert.equal(res1.format, "cards");
assert.equal(res1.blocks.length, 1);
assert.equal(res1.blocks[0].level, "info");
assert.deepEqual(res1.blocks[0].hosts, ["web01.corp.example.mil"]);
assert.deepEqual(res1.blocks[0].rows, [1]);
assert.equal(res1.blocks[0].job, null);
const res2 = validateClientCards("plain prose", null, 5, []);
assert.equal(res2.format, "plain");
console.log("CLIENT_FUZZ_OK");
"""
        )
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        self.assertIn("CLIENT_FUZZ_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
