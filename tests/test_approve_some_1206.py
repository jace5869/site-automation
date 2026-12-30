"""Workflow 49. Run both HTTP handlers in memory, including the shipped disk action and real plan filters."""
import copy
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jinja2
import yaml

import test_site_portal as portal
from test_site_portal import APPR, JDOE, FILES, cert, fake_aap, sp
from test_disk_cleanup_1920 import (ROLE, FINDING, HOST, RULES, ROWS, assertions, disk_cleanup_result,
                                    site_approval_items, site_approval_summary)


class DiskRole(unittest.TestCase):
    def test_existing_workflow_accepts_extra_vars(self):
        catalog = yaml.safe_load((Path(FILES) / "workflows.yml").read_text())
        workflow = next(w for w in catalog["workflows"] if w["name"] == WORKFLOW)
        self.assertEqual(workflow["prompts"], {"variables": True, "limit": True})

    def test_how_to_and_fixes(self):
        doc = (ROLE.parents[1] / "docs/SITE_PORTAL.md").read_text().split("### Clean up (workflow 49)")[1].split("### Restart")[0]
        for text in ("Deny and plan again", "another approver", "disk_cleanup_only", "SA-DISK-07", "SA-DISK-08",
                     "SA-DISK-09", "SA-DISK-10"):
            self.assertIn(text, doc)

    def test_only_list_of_distinct_kinds(self):
        guard = yaml.safe_load((ROLE / "tasks/guard.yml").read_text())
        check = next(t["ansible.builtin.assert"] for t in guard if "SA-DISK-07" in str(t))
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.filters.update(type_debug=lambda v: type(v).__name__, difference=lambda a, b: list(set(a) - set(b)))
        tests = [env.compile_expression(expr) for expr in check["that"]]
        for v in (None, 1, False, {}, {"tmp": 1}, "", "tmp", ["tmp", "tmp"], ["junk"], [False], [[]], [{}]):
            self.assertFalse(all(t(disk_cleanup_only=v) for t in tests), v)
        for v in ([], ["dnf"], ["tmp", "dnf", "journal", "rotated", "crash", "audit"]):
            self.assertTrue(all(t(disk_cleanup_only=v) for t in tests), v)

    def test_limit_plan_and_refuse_wider_cleanup(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["disk_cleanup_only"], [])
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        kinds = jinja2.Environment().compile_expression(tasks[2]["vars"]["_kinds"][2:-2].strip())
        self.assertEqual(kinds(_dc_phase="plan", **defaults), ["tmp", "dnf", "journal", "rotated", "crash", "audit"])
        only = ["rotated"]
        self.assertEqual(kinds(_dc_phase="plan", disk_cleanup_only=only), only)
        lines = "\n".join(s for s in ROWS.splitlines() if not s.startswith(("kind tmp", "kind audit", "big ")))
        result = disk_cleanup_result(lines, RULES, FINDING, 4711, "plan", only=only)
        self.assertEqual(result["plan"]["kinds"], only)
        self.assertIn("Planned with only: rotated", result["title"])
        plan = result["plan"]
        args = dict(awx_workflow_job_id=17, disk_cleanup_plan_workflow="17", inventory_hostname=HOST,
                    finding=FINDING, finding_job={"id": 4711}, _dc_rules=RULES, disk_cleanup_plan={HOST: plan},
                    _approved=plan)
        self.assertTrue(assertions(tasks[1], disk_cleanup_only=only, **args))
        self.assertFalse(assertions(tasks[1], disk_cleanup_only=["audit"], **args))
        self.assertEqual(kinds(_dc_phase="apply", disk_cleanup_only=["audit", "rotated"], _approved=plan), only)

    def test_limited_scan_does_not_walk_whole_mount(self):
        with tempfile.TemporaryDirectory(prefix="disk-test.") as tmp:
            root = Path(tmp)
            (root / ".disk-test").touch()
            (root / "bin").mkdir()
            df = root / "bin/df"
            df.write_text('#!/bin/bash\nif [[ $1 == --output=target ]]; then echo "$PWD_ROOT"; else echo "9000 1000 90%"; fi\n')
            df.chmod(0o755)
            cache = root / "var/cache/dnf"
            cache.mkdir(parents=True)
            (cache / "sample.rpm").write_bytes(b"sample")
            (root / "outside").write_bytes(b"outside")
            cmd = ["bash", str(ROLE / "files/disk_clean.sh"), "scan-only", "/", "dnf", "forwarded",
                   "30", "30", "30", "7", "0", "0", "--test-root", tmp]
            output = subprocess.check_output(cmd, env={"PWD_ROOT": tmp}, text=True, timeout=10)
            self.assertNotIn("big ", output)
            self.assertEqual(output.count("kind "), 1)
            self.assertEqual(disk_cleanup_result(output, RULES, FINDING, 4711, "plan", only=["dnf"])["plan"]["kinds"], ["dnf"])


REQUEST = portal.DeployPlanPages.request
URL = "/api/approvals/replan"
BODY = {"approval": 93, "kinds": ["rotated"]}
WORKFLOW = "Disk - clean up (approved)"
DENY = "workflow_approvals/93/deny/"
LAUNCH = "workflow_job_templates/49/launch/"
CN = sp.who(cert(APPR))[0]


class ApproveSome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        templates = copy.deepcopy(fake_aap.STATE["templates"])
        self.template = dict(id=49, name=WORKFLOW, approval=True, ask_variables_on_launch=True,
                             ask_limit_on_launch=True, survey_enabled=False, inventory=3)
        templates["workflow_job_templates"].append(self.template)
        self.jobs = {}
        for ctx in (patch.dict(fake_aap.STATE, jobs=self.jobs, approvals={}, templates=templates,
                               inventories=[dict(id=3, name="Site hosts", hosts=[HOST])]), patch.object(fake_aap, "LOG", "")):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.values = dict(target=HOST, report_job="4711", finding_id=FINDING["id"])
        self.seed()
        action = yaml.safe_load((Path(FILES) / "actions.yml").read_text())["actions"]["disk_cleanup"]
        path = Path(tmp.name) / "actions.json"
        path.write_text(json.dumps({"actions": {"disk_cleanup": action}}))
        cfg = sp.Config({"PORTAL_DATA": tmp.name, "PORTAL_ACTIONS": str(path), "PORTAL_APPROVERS": json.dumps([CN]),
                         "PORTAL_REQUESTERS": json.dumps([CN]), "PORTAL_TIME_ZONE": "Europe/Berlin"})
        self.posts, self.replies = [], {}
        api = portal.StubApi(self.route)
        self.p = sp.Portal(cfg, aap=sp.Aap(cfg, api=api), cache_catalog=False, start_ad=False)
        self.p.aap.ids["disk_cleanup"] = (49, "")
        self.handler = sp.make_handler(cfg, self.p, str(Path(FILES) / "static"))

    def seed(self):
        now = time.time() - 300
        result = disk_cleanup_result(ROWS, RULES, FINDING, 4711, "plan")
        summary = site_approval_summary(site_approval_items({HOST: result["items"]}), result["title"])
        self.art = dict(disk_cleanup_plan={HOST: result["plan"]}, disk_cleanup_plan_workflow="91", site_approval_summary=summary)
        self.jobs[91] = dict(id=91, type="workflow_job", name=WORKFLOW, template=49, created=now, nodes=[92, 93],
                             extra_vars=dict(self.values, portal_requested_by="requester", ignored="ignore"), limit=HOST)
        self.jobs[92] = dict(id=92, type="job", name="Disk - plan a clean up", created=now, arts=self.art)
        self.jobs[93] = dict(id=93, type="workflow_approval", name="Approve the clean up?", created=now, status="pending")
        fake_aap.STATE["approvals"][93] = dict(self.jobs[93], workflow=91, expires=now + 3600)

    def route(self, method, path, body):
        if method == "POST":
            self.posts.append((path, body))
        if path in self.replies:
            reply = self.replies[path]
            if isinstance(reply, Exception):
                raise reply
            return reply
        if method == "GET" and path == "workflow_approvals/93/":
            return 200, dict(fake_aap.STATE["approvals"][93], timed_out=False)
        return REQUEST(fake_aap.H, fake_aap.BASE + path, {"Authorization": "Bearer " + fake_aap.TOKEN}, body)

    def post(self, body=BODY, dn=APPR, url=URL, **headers):
        h = dict(cert(dn), Host="portal.corp.example.mil", Origin="https://portal.corp.example.mil")
        h.update({"X-Portal-Token": self.p.token(sp.who(h)[0]), "Content-Type": "application/json"})
        return REQUEST(self.handler, url, dict(h, **headers), body)

    def refused(self, *args, **kwargs):
        code, result = self.post(*args, **kwargs)
        self.assertIn(code, (400, 403, 404, 409, 502), result)
        self.assertRegex(result["error"], r"^SA-DISK-\d+: [^\n]+$")
        self.assertEqual(self.posts, [])
        return code

    def test_button_and_sizes_only_on_this_pending_workflow(self):
        a = self.p.approval_of(91, CN)
        self.assertIn("Approve only some...", sp.decide_box_html(self.p.cfg, a))
        self.assertEqual(a["plan"]["disk_choices"], [{"kind": "rotated", "label": "Rotated logs in /var/log", "size": "800 B"},
                                                      {"kind": "audit", "label": "Rotated audit logs", "size": "200 B"}])
        for change in (dict(workflow=WORKFLOW + " copy"), dict(action="other"), dict(may_decide=False)):
            self.assertNotIn("Approve only some...", sp.decide_box_html(self.p.cfg, dict(a, **change)))

    def test_no_choices_for_one_kind_or_bad_count(self):
        for kinds, changes in ((["rotated"], 1), (["rotated"], True), (["rotated", "audit"], 2.0), (["rotated", "audit"], 1)):
            self.p.wf_info.clear()
            self.p.pend = None
            self.art["disk_cleanup_plan"][HOST]["kinds"] = kinds
            self.art["site_approval_summary"]["counts"]["changes"] = changes
            a = self.p.approval_of(91, CN)
            self.assertEqual(a["plan"]["disk_choices"], [])
            self.assertNotIn("Approve only some...", sp.decide_box_html(self.p.cfg, a))
            self.assertEqual(self.refused(), 400)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_dialog_selection_and_post(self):
        js = (Path(FILES) / "static/portal.js").read_text()
        dialog = js[js.index("function diskDialog("):js.index("function decider(")]
        choices = self.p.approval_of(91, CN)["plan"]["disk_choices"]
        subprocess.run(["node", "-e", dialog + """
const assert = require("node:assert/strict"), ticks = [], buttons = [];
const document = {body:{append(){}}}, BASE = "/portal/", location = {assign(url){this.url = url}};
let change, hint, sent;
function el(tag, cls, text) {
  const e = {append(){}, setAttribute(){}, addEventListener(_, cb){change = cb}, showModal(){}, textContent:text};
  if (tag === "input") ticks.push(e);
  if (tag === "button") buttons.push(e);
  if (cls === "state") hint = e;
  return e;
}
async function post(path, body) { sent = [path, body]; return {job_id: 100}; }
diskDialog(93, JSON.parse(process.argv[1]), () => {});
const send = buttons[1];
assert.equal(send.textContent, "Deny and plan again");
assert.equal(ticks.length, 2);
assert.ok(send.disabled && ticks.every(t => !t.checked));
ticks[0].checked = true; change(); assert.ok(!send.disabled);
ticks[1].checked = true; change(); assert.ok(send.disabled && hint.textContent.includes("use Approve"));
ticks[1].checked = false; change();
send.onclick().then(() => {
  assert.deepEqual(sent, ["api/approvals/replan", {approval:93, kinds:["rotated"]}]);
  assert.equal(location.url, "/portal/jobs/100");
});
""", json.dumps(choices)], check=True, timeout=10)

    def test_session_method_and_csrf(self):
        for h in ({"X-Portal-Token": "bad"}, {"Origin": "https://example.mil"}, {"Content-Type": "text/plain"}):
            self.assertEqual(self.post(**h)[0], 403)
        self.assertIn(REQUEST(self.handler, URL, cert(APPR))[0], (404, 405))
        self.assertIsNone(REQUEST(self.handler, URL, {}, BODY))
        self.assertFalse(self.posts)

    def test_both_rights_required(self):
        self.refused(dn=JDOE)
        with patch.dict(self.p.actions["disk_cleanup"], who=[]):
            self.refused()
        fake_aap.STATE["approvals"][93]["caps"] = {"approve": False}
        self.refused()

    def test_starter_cannot_replan_own_approval(self):
        self.jobs[91]["created_by"] = CN
        self.assertEqual(self.refused(), 403)

    def test_bad_picks_and_extra_fields(self):
        for v in ([], ["tmp"], ["audit", "rotated"], ["audit", "audit"], ["audit", 1], [{}], [None],
                  "audit", 1, True, None, {}, ["tmp", "journal", "crash", "dnf", "audit", "rotated"]):
            self.assertLess(self.refused(dict(BODY, kinds=v)), 500)
        for body in ([], {}, dict(BODY, approval=True), dict(BODY, target="app02"), dict(BODY, report_job="9"),
                     dict(BODY, finding_id="disk_full:app02:/"), dict(BODY, approval=94)):
            self.assertLess(self.refused(body), 500)

    def test_mismatch_and_action_rules(self):
        for changes in (dict(name=WORKFLOW + " copy"), dict(template=50), dict(force="failed")):
            self.p.wf_info.clear()
            with patch.dict(self.jobs[91], changes):
                self.assertLess(self.refused(), 500)
        for key, bad in (("report_job", "x"), ("target", "app02"), ("finding_id", "other")):
            self.p.wf_info.clear()
            with patch.dict(self.jobs[91]["extra_vars"], {key: bad}):
                self.assertLess(self.refused(), 500)
        with patch.dict(self.template, ask_variables_on_launch=False):
            self.refused()

    def test_deny_then_launch_from_aap_and_repeat(self):
        code, out = self.post()
        self.assertEqual(code, 201, out)
        extra = dict(self.values, disk_cleanup_only=["rotated"], portal_requested_by=CN)
        self.assertEqual(self.posts, [(DENY, {}), (LAUNCH, {"limit": HOST, "extra_vars": extra})])
        self.assertEqual(self.jobs[out["job_id"]]["extra_vars"], extra)
        self.posts.clear()
        self.assertEqual(self.refused(), 404)

    def test_recheck_displayed_plan_and_job(self):
        self.assertTrue(self.p.approval_of(91, CN)["plan"]["disk_choices"])
        with patch.dict(self.jobs[92], force="failed"):
            self.assertLess(self.refused(), 500)
        with patch.dict(self.art, disk_cleanup_plan_workflow="90"):
            self.assertLess(self.refused(), 500)
        with patch.dict(self.art["disk_cleanup_plan"][HOST], kinds=["audit"]):
            self.assertLess(self.refused(), 500)
        with patch.dict(self.jobs[91]["extra_vars"], finding_id="other"), patch.dict(self.art["disk_cleanup_plan"][HOST], finding="other"):
            self.assertLess(self.refused(), 500)

    def test_unconfirmed_denial_never_launches(self):
        for reply in ((400, {}), (200, "<html>"), (204, {}), TimeoutError()):
            self.replies[DENY] = reply
            self.assertEqual(self.post()[0], 502)
            self.assertEqual(self.posts, [(DENY, {})])
            self.posts.clear()

    def test_failed_node_alone_does_not_confirm_denial(self):
        self.jobs[93]["force"] = "failed"
        self.replies[DENY] = (200, {})
        failed = dict(id=93, status="failed", timed_out=False)
        for reply in ((200, dict(failed, timed_out=True)), (200, dict(failed, status="pending")),
                      (200, dict(failed, status="successful")), (200, dict(failed, id=94)), (200, dict(failed, id=93.0)),
                      (200, dict(id=93, status="failed")), (200, "<html>"), (503, failed), TimeoutError()):
            self.replies["workflow_approvals/93/"] = reply
            code, out = self.post()
            self.assertEqual(code, 502, reply)
            self.assertIn("SA-DISK-09", out["error"])
            self.assertEqual(self.posts, [(DENY, {})])
            self.posts.clear()

    def test_unavailable_before_deny(self):
        unavailable = 502, {"error": "SA-DISK-09: Could not confirm the approval in AAP - refresh Approvals."}
        template = "workflow_job_templates/49/"
        for code in (-1, 503):
            for path in ("workflow_jobs/91/", "jobs/92/", template):
                with patch.dict(self.replies, {path: (code, {})}):
                    self.assertEqual(self.post(), unavailable, path)
                    self.assertEqual(self.posts, [])
            # Fail only the final template read, after inventory and launch access were checked.
            with patch.dict(self.replies), patch.object(self.p, "launch_guard", side_effect=lambda *a: self.replies.update({template: (code, {})})):
                self.assertEqual(self.post(), unavailable)
                self.assertEqual(self.posts, [])

    def test_launch_failure(self):
        for reply in ((500, {}), (201, None), (200, {}), (201, {"workflow_job": True}), (201, {"id": "123"}),
                      (201, {"id": 100, "job": 91}), (201, {"workflow_job": 1, "id": True}), (201, {"id": 100, "job": 100.0}),
                      (201, {"id": 100, "ignored_fields": {"extra_vars": {}}}), TimeoutError()):
            self.seed()
            self.replies[LAUNCH] = reply
            code, out = self.post()
            self.assertEqual(code, 502)
            self.assertRegex(out["error"], "SA-DISK-10: .*denied.*Start Clean up again from the finding")
            self.assertEqual([p for p, _ in self.posts], [DENY, LAUNCH])
            self.posts.clear()

    def test_odd_aap(self):
        for reply in ((200, None), (200, {"extra_vars": None}), (200, [1]), (200, "<html>"), TimeoutError()):
            self.replies["workflow_jobs/91/"] = reply
            self.refused()
        self.replies.clear()
        for bad in (None, "audit", [], ["rotated", {}], ["rotated", "rotated"]):
            self.p.wf_info.clear()
            self.art["disk_cleanup_plan"][HOST]["kinds"] = bad
            self.refused()

    def test_whole_decisions_unchanged(self):
        for decision in ("approve", "deny"):
            def whole():
                self.seed()
                self.posts.clear()
                response = self.post({"plan": ""} if decision == "approve" else {}, url="/api/approvals/93/" + decision)
                self.assertEqual(response, (200, {"ok": True, "decision": decision, "workflow_job": 91}))
                self.assertEqual(self.posts, [("workflow_approvals/93/" + decision + "/", {})])
                return response, self.posts[:]
            before = whole()
            self.seed()
            status, new = self.post()
            self.assertEqual(status, 201)
            self.jobs[new["job_id"]]["force"] = "failed"
            self.assertEqual(before, whole())


if __name__ == "__main__":
    unittest.main()
