"""The portal's check receipt, report reference and card flow, offline."""
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml
from jinja2.nativetypes import NativeEnvironment
import test_findings_artifact as findings
from test_lvm_grow import Fake, HOST, ROOT, lvm

FILES = ROOT / "roles/site_portal_stack/files"
sys.path[:0] = [str(ROOT / "plugins/filter"), str(ROOT / "plugins/module_utils"), str(FILES)]
import site_portal as sp  # noqa: E402
import site_filters as reports  # noqa: E402
import disk_report_filters as disk  # noqa: E402

ACTION = "lvm_grow"
FID = "disk_full:" + HOST + ":/var"
USER = "DOE.JANE.Q.1234567890"


class Portal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        actions = yaml.safe_load((FILES / "actions.yml").read_text())
        self.actions = actions["actions"]
        (self.tmp / "actions.json").write_text(json.dumps(actions))
        cfg = sp.Config({"PORTAL_DATA": temp.name, "PORTAL_ACTIONS": str(self.tmp / "actions.json"),
                         "PORTAL_AAP_URL": "https://aap.corp.example.mil", "PORTAL_INVENTORY": "SITEA",
                         "PORTAL_FINDING_PLAYBOOKS": '["disk_report.yml"]'})
        self.portal = sp.Portal(cfg, start_ad=False)
        self.portal.refresh = lambda: None
        self.portal.aap.call = self.call
        self.portal.aap.host_known = lambda host, inv: host == HOST
        self.portal.aap.inventory_items = lambda *a, **kw: {"items": [], "matches": 0}
        self.portal.aap.ids[ACTION] = (54, "")
        self.layout = self.check_layout(dict(report_job="907", finding_id=FID, target=HOST))
        self.sent = []

    def check_layout(self, values):
        tasks = yaml.safe_load((ROOT / "roles/lvm_grow/tasks/main.yml").read_text())
        ref = next(t for t in tasks if t.get("ansible.builtin.include_role", {}).get("name") == "finding_ref")
        module = findings._module()
        job_id = int(values["report_job"])
        api = findings.FakeApi({job_id: self.call("GET", "jobs/%d/" % job_id)[1]})
        finding, _, why = module.find(api, job_id, values["finding_id"], values["target"],
                                      ref["vars"]["finding_ref_kinds"], playbooks=["disk_report.yml"],
                                      now=module._time("2026-12-15T12:00:00Z"))
        self.assertEqual(why, "")
        # Render the role's actual set_stats expression with the verified finding.
        artifact = next(t["ansible.builtin.set_stats"]["data"]["lvm_layout"] for t in tasks
                        if "lvm_layout" in t.get("ansible.builtin.set_stats", {}).get("data", {}))
        env = NativeEnvironment()
        env.filters["combine"] = lambda left, right: dict(left, **right)
        return env.from_string(artifact).render(_lvm=lvm.run(Fake()), inventory_hostname=values["target"],
                                                finding=finding, **values)

    def call(self, method, path, body=None):
        job = dict(id=10, name="Linux - volume layout check", inventory=3, ask_limit_on_launch=True,
                   ask_variables_on_launch=True, playbook="playbooks/lvm_layout.yml")
        if method == "POST":
            self.sent.append(body)
            if "finding_id" in body["extra_vars"]:
                self.layout = self.check_layout(body["extra_vars"])
            return 201, {"id": 908}
        if path.startswith("job_templates/?name="):
            return 200, {"results": [job]}
        if path.startswith("job_templates/10/"):
            return 200, job
        if path.startswith("workflow_job_templates/54/"):
            return 200, dict(job, name="Grow a Linux volume (approved)", id=54, results=[], count=0)
        if path == "jobs/907/":
            entry = dict(host=HOST, kind="disk_full", id=FID, data=dict(os="linux", mount="/var"))
            return 200, dict(playbook="playbooks/disk_report.yml", status="successful",
                             finished="2026-12-15T11:00:00Z", artifacts={"site_findings": {HOST: [entry]}})
        if path == "jobs/908/":
            return 200, dict(status="successful", artifacts=dict(lvm_layout=self.layout))
        raise AssertionError(path)

    def launch(self, values, cn=USER):
        return self.portal.launch(cn, "192.0.2.1", ACTION, values)

    def test_artifact_bound_to_user_job_host_and_run(self):
        code, result = self.launch(dict(phase="check", report_job="907", finding_id=FID, target="forged"))
        self.assertEqual(code, 201, result)
        self.assertEqual(self.sent[0]["limit"], HOST)
        self.assertEqual(set(self.sent[0]["extra_vars"]), {"target", "finding_id", "report_job", "portal_requested_by"})
        request = dict(target=HOST, check_job=908, receipt=result["receipt"])
        self.assertEqual(self.launch(dict(request, phase="poll"))[1]["layout"]["prefill"], "/var")
        valid = dict(request, lvm_mount="/home", lvm_grow_gib="3")
        for field, value in (("lvm_mount", "/boot"), ("lvm_mount", "/madeup"), ("lvm_grow_gib", "24"),
                             ("lvm_grow_gib", "1.5"), ("receipt", ""), ("check_job", 907), ("target", "forged"), ("lvm_room", "x")):
            self.assertIn(self.launch(dict(valid, **{field: value}))[0], [400, 403])
        self.assertEqual(self.launch(valid, "other")[0], 403)
        self.assertEqual(len(self.sent), 1)
        code, result = self.launch(valid)
        self.assertEqual(code, 201, result)
        self.assertEqual(self.sent[-1]["extra_vars"]["lvm_room"], self.layout["lvs"][2]["room"])

    def test_request_below_one_extent(self):
        self.layout["vgs"][0]["extent"] = 2 * lvm.GIB
        code, result = self.launch(dict(phase="check", target=HOST))
        self.assertEqual(code, 201, result)
        request = dict(target=HOST, check_job=908, receipt=result["receipt"], lvm_mount="/home", lvm_grow_gib="1")
        self.assertEqual(self.launch(request)[0], 400)

    def test_disk_row(self):
        row = dict(mount="/var", pct=94)
        sections = disk.disk_report_sections([dict(inventory_hostname=HOST, check_disk_inventory=dict(filesystems=[row]))])
        report = reports.findings_report({HOST: [dict(id="disk:/var", check="disk", severity="critical", data=row, summary="Full")]},
                                         "Disk space report", extra=sections,
                                         portal=dict(actions=self.actions, job="907", url="https://app01.corp.example.mil/portal"))
        sec = next(s for s in report["sections"] if s.get("columns", [""])[-1] == "Fix")
        self.assertEqual([b["label"] for b in sec["buttons"][0]], ["Clean up", "Grow volume"])
        self.assertNotIn("mount=", sec["buttons"][0][1]["url"])

    def page(self):
        return sp.action_page(self.portal.cfg, self.portal, USER, ACTION,
                              dict(report_job=["907"], finding_id=[FID], target=["forged"], mount=["/forged"]))

    def test_page(self):
        html = self.page()
        self.assertIn("lvm-grow.js", html)
        self.assertIn("lvm-grow.css", html)
        self.assertNotIn("forged", html)
        self.assertNotIn("style=", html.split('id="lvg"')[1])
        plan = sp.approval_summary(lvm.run(Fake())["summary"])
        box = sp.decide_box_html(self.portal.cfg, dict(id=1, plan=plan, may_decide=True))
        self.assertIn("lvextend", box)
        self.assertIn("Expected", box)
        self.assertIn("Approve", box)

    @unittest.skipUnless(shutil.which("google-chrome") or shutil.which("chromium"), "Chrome not installed")
    def test_chrome(self):
        # Use the real rendered page and assets with a file-local fake transport.
        mount = "/data; id 'quoted'"
        next(v for v in self.layout["lvs"] if v["mount"] == "/data")["mount"] = mount
        self.layout["vgs"][0].update(extent=2 * lvm.GIB, free_bytes=4 * lvm.GIB, can_grow_bytes=24 * lvm.GIB)
        page = self.page().replace("/portal/static/", (FILES / "static").as_uri() + "/")
        (self.tmp / "fixture.js").write_text("const expectedDf=" + json.dumps("df -h -- " + shlex.quote(mount)) +
                                             "; const layout=" + json.dumps(self.layout) + ";\n" + """
window.fetch = async (url, opts) => {
  const values = JSON.parse(opts?.body || "{}").vars || {};
  const data = values.phase === "check" ? {target:layout.host, job_id:908, url:"jobs/908", receipt:"signed"} :
    values.phase === "poll" ? {layout} : {items:[], matches:0};
  return new Response(JSON.stringify(data));
};
window.addEventListener("load", () => setTimeout(() => {
  const q = s => document.querySelector(s);
  function fit() {
    if (document.documentElement.scrollWidth > innerWidth ||
        [...document.querySelectorAll("#lvg .panel,#lvg .lvg-card,#lvg .lvg-foot")].some(n => n.scrollWidth > n.clientWidth + 1))
      throw Error("overflow");
  }
  for (const skin of ["light", "dark"]) {
    document.documentElement.dataset.theme = skin;
    fit();
    if (!q('.lvg-card[aria-pressed=true]').textContent.includes("/var")) throw Error("finding");
    if (!q(".lvg-plan").textContent.includes("+100%FREE")) throw Error("max");
    [...document.querySelectorAll(".lvg-card")].find(b => b.textContent.includes("/home")).click();
    const input = q("#lvg input[type=number]");
    input.value = 99; input.oninput();
    if (!q(".lvg-foot button").disabled || !q(".lvg-size .lvg-error").textContent) throw Error("range");
    input.value = 1; input.oninput();
    if (!q(".lvg-foot button").disabled) throw Error("extent");
    input.value = 3; input.oninput();
    if (!q(".lvg-foot").textContent.includes("+2 GiB")) throw Error("rounded");
    q(".lvg-foot button").click();
    if (!q(".lvg-plan").textContent.includes("-l +1 ") || !q(".lvg-plan s")) throw Error("commands");
    fit();
    q(".lvg-foot button").click();
    [...document.querySelectorAll(".lvg-card")].find(b => b.textContent.includes("/data;")).click();
    if (q(".lvg-plan li:last-child code").textContent !== expectedDf) throw Error("quoting");
    [...document.querySelectorAll(".lvg-card")].find(b => b.textContent.includes("/var")).click();
  }
  document.body.dataset.checked = "passed";
}, 500));
""")
        (self.tmp / "page.html").write_text(page.replace("<head>", '<head><script src="fixture.js"></script>'))
        for width in (1280, 800):
            with self.subTest(width=width):
                proc = subprocess.run([shutil.which("google-chrome") or shutil.which("chromium"), "--headless=new",
                                       "--no-sandbox", "--disable-gpu", "--disable-background-networking", "--dump-dom",
                                       "--user-data-dir=" + str(self.tmp / str(width)), "--window-size=%d,980" % width,
                                       "--virtual-time-budget=3000", (self.tmp / "page.html").as_uri()],
                                      capture_output=True, text=True, timeout=60)
                self.assertIn('data-checked="passed"', proc.stdout, proc.stderr[-600:])


if __name__ == "__main__":
    unittest.main()
