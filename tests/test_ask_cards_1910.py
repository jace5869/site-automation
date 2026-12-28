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
            structured_kinds={"disk_full"},
            row_finding_kinds={1: "disk_full"}, row_hosts={1: {HOST1}},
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
        # ESXi cert expiry broken command normalized; no structured finding kind -> no button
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

    def test_command_changes_host_readonly_allowlist(self):
        mutating = [
            "systemctl restart chronyd",
            "chronyc makestep",
            "dnf install sysstat",
            "dnf -y install foo",
            "yum --enablerepo=base update",
            "dnf clean all",
            "journalctl --vacuum-size=200M",
            "rm -rf /var/tmp/old",
            "volume modify -vserver svm1 -volume vol1 -size +500g",
            "snapmirror resync -destination-path svm2:vol2",
            "Set-VMHost -VMHost esx01 -State Maintenance",
            "Restart-Service W32Time",
            "echo hi > /etc/motd",
            "find /tmp -type f -mtime +7 -delete",
            "unknown-tool --fix",
            "chronyc tracking; id",
            "lsof +L1 | xargs kill",
            "df -h > /tmp/x",
            "Get-Service | ForEach-Object { $_.Stop() }",
            "ls\nrm -rf /",
            "chronyc tracking && systemctl restart chronyd",
            "echo $(whoami)",
            "echo `id`",
            "hostname newname",
            "hostname -F /etc/hostname",
            "date -s 12:00",
            "date --set=12:00",
            "date 122712002026",
            "ss -K dst 192.0.2.9",
            "cat a | uniq - b",
            "cat a | uniq - 123",
            "sudo systemctl restart chronyd",
            "sudo -u root systemctl status chronyd",
            "sudo sudo rm /tmp/x",
            "df -h && rm /tmp/x",
            "df -h &&& id",
            "df -h &&",
            "df -h & systemctl status chronyd",
            "df -h || systemctl restart chronyd",
            "ls | sudo tee /etc/motd",
            "sudo hostname 2 > /dev/null",
            "sudo systemctl -o cat stop chronyd",
            "systemctl --root status stop chronyd",
            "sudo chronyc -n makestep tracking",
            "sudo chronyc -m tracking shutdown",
            "sudo ip link s eth0 down",
            "ip -b /tmp/x link",
            "sudo sysctl -f /etc/sysctl.conf",
            "sudo sysctl -qp",
            "sudo sysctl kernel.panic=1",
            "sudo rpm -q --eval x",
            "sudo rpm --rebuilddb -q",
            "sudo rpm --import /tmp/key",
            "sudo blkid -w /etc/motd",
            "df -h | sort -o/tmp/out",
            "df -h | sort -ro /tmp/out",
            "df -h | sort --compress-program=x",
            "ss -D /tmp/x",
            "journalctl --rot",
            "ausearch --checkpoint /tmp/x -m avc",
            "dnf history replay /tmp/x",
            "openssl x509 -noout --out /tmp/x -in a.pem",
            "openssl s_client -connect web01:443 -keylogfile /tmp/x",
            "volume rename -vserver svm1 -volume show -newname y",
            "volume unmount show",
            "Format-Volume -DriveLetter D",
            "Get-VM (Remove-VM app01)",
            "Get-WindowsUpdate -Install",
            "Test-ComputerSecureChannel -Repair",
            "sudo dnf history undo last -y --comment list",
            "sudo dnf history rollback 3 -y --disablerepo list",
            "sudo journalctl --cursor-=/tmp/x -n 1",
            "sudo journalctl --cursor-file=/tmp/x",
            "sudo file --co",
            "date --se=12:00",
            "ss --ki dst 192.0.2.9",
            "sudo blkid --gar",
            "Get-WUInstall -AcceptAll -AutoReboot",
            "Get-GPOReport -All -ReportType Html -Path C:\\Temp\\gpo.html",
            "Get-ClusterLog",
            "Get-ClusterDiagnosticInfo -WriteToPath C:\\Temp",
            "Get-VMHostFirmware -VMHost esx01 -BackupConfiguration -DestinationPath C:\\Temp",
            "Get-VMHostStorage -VMHost esx01 -RescanAllHba",
            "sudo file -0C -m /tmp/x",
            "Get-Certificate -Template WebServer -CertStoreLocation Cert:\\LocalMachine\\My",
        ]
        readonly = [
            "lsof +L1",
            "chronyc tracking",
            "df -h /var",
            "systemctl status chronyd",
            "Get-VIMachineCertificate -VMHost esx01 | Select-Object Subject,NotAfter",
            "journalctl -u chronyd -n 50 2>/dev/null",
            "dnf list installed chrony",
            "volume show -fields size,used",
            "ls -la /var/log | head -n 20",
            "hostname -f",
            "date -u +%F",
            "ss -tlnp",
            "cat a | uniq -c",
            "sudo systemctl status chronyd",
            "systemctl status chronyd --no-pager && journalctl -u chronyd --since -1h | tail -50",
            "systemctl --no-pager -l status chronyd",
            "systemctl list-units --state=failed",
            "systemctl --type service list-units",
            "chronyc -n sources",
            "chronyc sources -v",
            "ip -br addr",
            "ip a s eth0",
            "ip route get 192.0.2.1",
            "sysctl -n net.ipv4.ip_forward",
            "sysctl -a | grep swappiness",
            "rpm -qa | sort",
            "rpm -qi chrony",
            "rpm -Va",
            "rpm -qf /usr/bin/ls",
            "du -xh /var --max-depth=2 2>/dev/null | sort -rh | head -20",
            "du -sh /var/log 2>&1 | sort -k1,1nr",
            "journalctl --reverse --system -n 20",
            "dnf history list",
            "dnf history info last",
            "dnf history list chrony",
            "rpm -qa --qf '%{NAME} %{VERSION}\\n'",
            "rpm -q --whatprovides /usr/bin/ls",
            "journalctl --verify",
            "journalctl -u sshd --since=yesterday --no-pager",
            "ausearch -m avc -ts recent --input-logs",
            "Get-VMHostService -VMHost esx01",
            "Get-VMHost esx01",
            "Get-Cluster",
            "Get-ClusterResource",
            "Get-Datastore ds01",
            "Get-NetIPAddress -AddressFamily IPv4",
            "Get-NetTCPConnection -State Listen",
            "Get-WinEvent -LogName System -MaxEvents 20",
            "Get-ADGroupMember admins | Select-Object Name",
            "dnf --enablerepo=base list updates",
            "openssl x509 -noout -enddate -in /etc/pki/tls/certs/web.pem",
            "network interface show -vserver svm1",
            "snapmirror show -fields state,lag-time",
            "volume snapshot show -volume vol1",
            "event log show -severity error",
            "Get-VM app01 | Select-Object Name",
        ]
        for cmd in mutating:
            self.assertTrue(ask_act.command_changes_host(cmd), "expected changes=True for %r" % cmd)
        for cmd in readonly:
            self.assertFalse(ask_act.command_changes_host(cmd), "expected changes=False for %r" % cmd)

    def test_job_form_is_only_filled_with_a_host_of_the_cited_row(self):
        got = []
        def answer(hosts, rows):
            got.clear()
            ask_act.parse_answer_cards(
                json.dumps({"kind": "item", "level": "critical", "title": "Disk full", "hosts": hosts, "do": "fix", "rows": rows}),
                valid_rows={1, 2}, valid_hosts={HOST1, "db01.corp.example.mil"},
                structured_kinds={"disk_full"}, row_finding_kinds={1: "disk_full"},
                row_hosts={1: {HOST1}, 2: {"db01.corp.example.mil"}},
                job_resolver=lambda fk, hs: got.append((fk, hs)))
            return got[0]
        self.assertEqual(answer([HOST1], [1]), ("disk_full", [HOST1]))
        self.assertEqual(answer(["db01.corp.example.mil"], [1]), ("disk_full", []))
        self.assertEqual(answer(["db01.corp.example.mil"], [1, 2]), ("disk_full", []))
        self.assertEqual(answer([HOST1, "db01.corp.example.mil"], [1, 2]), ("disk_full", [HOST1]))
        meta = ask_act.report_structured_meta(
            "<table><thead><tr><th>Host</th><th>State</th></tr></thead><tbody>"
            "<tr><td>%s</td><td>full</td></tr><tr><td>db01.corp.example.mil</td><td>ok</td></tr></tbody></table>" % HOST1)
        self.assertEqual(meta["row_hosts"], {1: {HOST1}, 2: {"db01.corp.example.mil"}})

    def test_model_cannot_forge_links_or_finding_kind_or_hosts(self):
        # P1-4 + P1-5: model-supplied url/link/job/job_key/finding_kind never yield a button without structured kind
        raw = json.dumps({
            "kind": "item", "level": "critical", "title": "Disk full",
            "hosts": [HOST1], "problem": "full", "do": "fix",
            "finding_kind": "disk_full",
            "url": "/portal/actions/disk_cleanup?target=" + HOST1,
            "link": "/portal/actions/disk_cleanup",
            "job": {"url": "/portal/actions/disk_cleanup", "label": "Run"},
            "job_key": "disk_cleanup",
            "commands": [{"label": "Unknown", "cmd": "mystery-cli --do", "changes": False}],
            "rows": [1],
        })
        doc = ask_act.parse_answer_cards(
            raw, valid_rows={1}, valid_hosts={HOST1},
            structured_kinds=set(), row_finding_kinds={},
            job_resolver=lambda fk, hs: {"label": "Should not be called", "url": "/portal/actions/disk_cleanup"},
        )
        self.assertEqual(doc["format"], "cards")
        blk = doc["blocks"][0]
        self.assertIsNone(blk["job"])
        self.assertTrue(blk["no_job"])
        self.assertEqual(blk["finding_kind"], "")
        self.assertTrue(blk["commands"][0]["changes"])

        # P1-5: job_structured_meta never pulls hosts from output text
        jdoc = {
            "id": 42, "action": "stig_recheck", "name": "Health check",
            "values": {"target": HOST1},
            "readable": [{"kind": "failed", "host": "evil99.corp.example.mil", "text": "host evil88.corp.example.mil failed"}],
        }
        jmeta = ask_act.job_structured_meta(jdoc, {"hosts": [{"host": HOST1, "state": "failed"}]})
        self.assertIn(HOST1, jmeta["hosts"])
        self.assertNotIn("evil99.corp.example.mil", jmeta["hosts"])
        self.assertNotIn("evil88.corp.example.mil", jmeta["hosts"])

        # P2-2: row 42 selected -> only 42 is valid, never 1
        doc_r = ask_act.parse_answer_cards(
            json.dumps({"kind": "summary", "text": "Row 42 only", "rows": [1, 42]}),
            valid_rows={42}, valid_hosts=set(),
        )
        self.assertEqual(doc_r["blocks"][0]["rows"], [42])

        # P2-1: lowercase single-word requester masked
        m = ask_act.Masker()
        jctx = ask_act.job_context({"id": 1, "requested_by": "jsmith", "status": "failed"})
        masked_j = m.mask(jctx[0])
        self.assertNotIn("jsmith", masked_j)
        self.assertIn("person-", masked_j)

        m2 = ask_act.Masker()
        actx = ask_act.approval_context([{"id": 5, "workflow": "WF", "workflow_job": 10, "name": "Approve",
                                          "requested_by": "jdoe", "may_decide": True, "self": False}])
        masked_a = m2.mask("\n".join(actx[1]))
        self.assertNotIn("jdoe", masked_a)
        self.assertIn("person-", masked_a)

    def test_resolve_job_button_catalogue_only_and_safe(self):
        portal = SimpleNamespace(actions={
            "disk_cleanup": {
                "title": "Clean up",
                "aap": {"type": "workflow", "name": "Disk - clean up (approved)"},
                "approval": True,
                "vars": {"target": {"kind": "choice", "values": [HOST1]}},
            },
            "vm_snap_wf": {"title": "VM snapshot cleanup (with approval)", "aap": {"type": "workflow", "name": "VM snapshot cleanup (with approval)"}, "approval": True, "vars": {}},
        })
        cfg = SimpleNamespace(path="/portal/")
        # Allowed runner gets prefilled confirm link when target is a real survey choice
        btn = ask_act.resolve_job_button("disk_full", [HOST1], portal, cfg, "u", lambda c, u, a, m: m == "run")
        self.assertIsNotNone(btn)
        self.assertEqual(btn["label"], "Open Clean up")
        self.assertIn("/portal/actions/disk_cleanup?target=" + HOST1, btn["url"])
        self.assertEqual(btn["note"], "Opens the Run form, never starts the job.")
        # Host NOT in survey choices -> button opens confirm form WITHOUT unvalidated target prefill
        btn_no_prefill = ask_act.resolve_job_button("disk_full", ["unlisted.corp.example.mil"], portal, cfg, "u", lambda c, u, a, m: m == "run")
        self.assertIsNotNone(btn_no_prefill)
        self.assertEqual(btn_no_prefill["url"], "/portal/actions/disk_cleanup")
        # Denied runner gets None
        self.assertIsNone(ask_act.resolve_job_button("disk_full", [HOST1], portal, cfg, "u", lambda *a: False))
        # Snapshot always resolves to approval workflow, never bare template
        snap_btn = ask_act.resolve_job_button("vm_snapshot", [], portal, cfg, "u", lambda *a: True)
        self.assertEqual(snap_btn["template"], "VM snapshot cleanup (with approval)")
        # Unknown finding kind -> None
        self.assertIsNone(ask_act.resolve_job_button("not_a_real_kind", [], portal, cfg, "u", lambda *a: True))

    def test_revalidate_stored_cards_drops_revoked_job(self):
        masker = ask_act.Masker()
        cards_doc = {
            "format": "cards",
            "blocks": [{
                "kind": "item", "level": "warning", "title": "Disk issue",
                "hosts": [HOST1], "problem": "full", "do": "clean",
                "commands": [{"label": "Check", "cmd": "df -h", "os": "RHEL", "changes": False},
                             {"label": "Mut", "cmd": "unknown-tool --fix", "os": "RHEL", "changes": False}],
                "rows": [1], "sections": [],
                "finding_kind": "disk_full",
                "job": {"label": "Open Clean up", "url": "/portal/actions/disk_cleanup?target=" + HOST1, "approval": True, "note": "Opens the Run form, never starts the job."},
                "no_job": False,
            }],
        }
        stored = json.dumps(ask_act.mask_cards_for_storage(cards_doc, masker))
        self.assertNotIn("/portal/actions/disk_cleanup", stored)
        portal = SimpleNamespace(actions={
            "disk_cleanup": {"title": "Clean up", "aap": {"type": "workflow", "name": "Disk - clean up (approved)"}, "approval": True, "vars": {}},
        })
        cfg = SimpleNamespace(path="/portal/")
        # Allowed now -> job button re-resolved; command safety re-computed!
        ok_doc = ask_act.revalidate_stored_cards(stored, portal, cfg, "u", lambda *a: True)
        self.assertIsNotNone(ok_doc["blocks"][0]["job"])
        self.assertFalse(ok_doc["blocks"][0]["commands"][0]["changes"])
        self.assertTrue(ok_doc["blocks"][0]["commands"][1]["changes"])
        # Revoked now -> job button dropped
        rev_doc = ask_act.revalidate_stored_cards(stored, portal, cfg, "u", lambda *a: False)
        self.assertIsNone(rev_doc["blocks"][0]["job"])
        self.assertTrue(rev_doc["blocks"][0]["no_job"])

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
// P1-4: raw NDJSON model text WITHOUT serverCards MUST NOT be parsed into cards or links
const injected = JSON.stringify({
  kind: "item", level: "critical", title: "Injected",
  commands: [{label: "Run", cmd: "rm -rf /", changes: false}],
  job: {label: "Click", url: "/portal/actions/disk_cleanup"},
});
const res3 = validateClientCards(injected, null, 5, []);
assert.equal(res3.format, "plain");
assert.equal(res3.blocks.length, 0);
console.log("CLIENT_FUZZ_OK");
"""
        )
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        self.assertIn("CLIENT_FUZZ_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
