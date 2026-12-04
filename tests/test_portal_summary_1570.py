"""1.157.0: the deploy summary after every real deploy again, and "URL answers" from SA-PORTAL-41.

B1: 1.143.0 gated every "Verify | ..." task of roles/site_portal_stack/tasks/main.yml on "not _portal_preflight_done",
which check_before.yml always sets - the summary (each action's state in AAP, the templates found, the wall's and the
logo's lines, the lines to paste) never ran. Now: on every real run; the dry-run note in Check mode only.
B2: check_after.yml's "URL answers" said PASS from the in-app /healthz alone (SA-PORTAL-40) while SA-PORTAL-41 failed.
"""
import os
import unittest

import jinja2
import yaml

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TASKS = os.path.join(REPO, "roles", "site_portal_stack", "tasks")


def _load(name):
    with open(os.path.join(TASKS, name), encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _env():
    env = jinja2.Environment()
    env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
    return env


def _walk(tasks):
    for t in tasks or []:
        yield t
        for k in ("block", "rescue", "always"):
            yield from _walk(t.get(k))


class VerifySummary(unittest.TestCase):
    def test_check_before_always_sets_the_flag(self):
        facts = [t["ansible.builtin.set_fact"] for t in _walk(_load("check_before.yml")) if "ansible.builtin.set_fact" in t]
        self.assertTrue(any(f.get("_portal_preflight_done") is True for f in facts))

    def test_verify_tasks_run_on_real_deploys(self):
        verify = [t for t in _walk(_load("main.yml")) if str(t.get("name", "")).startswith("Verify |")]
        names = [t["name"] for t in verify]
        for want in ("Verify | summary", "Verify | AAP from the portal - each action, and ALLOW_JINJA_IN_EXTRA_VARS",
                     "Verify | the actions that point at your names (portal_aap_names)", "Verify | the service answers"):
            self.assertIn(want, names)
        for t in verify:
            self.assertNotIn("_portal_preflight_done", str(t.get("when", "")), t["name"])
            if t["name"].startswith("Verify | DRY RUN"):
                self.assertEqual(str(t["when"]).strip(), "ansible_check_mode")
            else:
                self.assertIn("not ansible_check_mode", str(t.get("when", "")), t["name"])

    def test_paste_lines_follow_the_way_used(self):
        main = _load("main.yml")
        way = next(t for t in _walk(main) if t.get("name") == "Verify | the way the proxy is wired (own nginx, or lines to paste)")
        env = _env()
        f = way["ansible.builtin.set_fact"]
        for eff, kept, own, paste in (("A", False, False, False), ("B", False, True, False), ("C", False, False, True), ("C", True, False, False)):
            ctx = {"_portal_effective_way": eff, "_portal_proxy_decision": {"existing_kept": kept}, "portal_own_nginx": False}
            self.assertEqual(env.from_string(f["_portal_verify_own"]).render(**ctx).strip(), str(own), eff)
            self.assertEqual(env.from_string(f["_portal_verify_paste"]).render(**ctx).strip(), str(paste), (eff, kept))
        lines = next(t for t in _walk(main) if t.get("name") == "Verify | the nginx lines to add")
        self.assertIn("_portal_verify_paste", lines["when"])


    def test_a_red_deploy_fails_after_its_summary(self):
        main = _load("main.yml")
        names = [t.get("name") for t in main]
        inc = next(t for t in main if t.get("name") == "Report | emit plain-text summary, logs, and optional HTML report")
        self.assertIs(inc["vars"]["_portal_report_fail_later"], True)
        self.assertEqual(names[-1], "Report | fail play when blocking checks failed")
        self.assertLess(names.index("Verify | summary"), len(names) - 1)
        early = next(t for t in _load("report.yml") if t.get("name") == "Report | fail play when blocking checks failed")
        self.assertIn("_portal_report_fail_later", early["when"])     # check-only and hard-stop runs still stop in report.yml


class UrlAnswers(unittest.TestCase):
    def _url(self, healthz_rc, c41):
        fact = next(t["ansible.builtin.set_fact"] for t in _walk(_load("check_after.yml"))
                    if t.get("name") == "After | compile SA-PORTAL-40..48 checks and summary lines")
        tpl = fact["_portal_after_summary"]["url"]
        checks = [c41] if c41 else []
        return _env().from_string(tpl).render(
            _portal_after_healthz={"rc": healthz_rc}, _portal_after_proxy={"checks": checks},
            portal_public_url="https://portal.example.mil/portal/").strip()

    def test_pass_only_when_sa_portal_41_passed(self):
        got = self._url(0, {"code": "SA-PORTAL-41", "status": "pass", "observed": "https://portal.example.mil/portal -> HTTP 301"})
        self.assertEqual(got, "PASS  https://portal.example.mil/portal/ (SA-PORTAL-41: https://portal.example.mil/portal -> HTTP 301)")

    def test_healthz_ok_but_url_fails_is_fail(self):
        got = self._url(0, {"code": "SA-PORTAL-41", "status": "fail", "observed": "HTTP 0"})
        self.assertTrue(got.startswith("FAIL  https://portal.example.mil/portal/ (SA-PORTAL-41: HTTP 0)"), got)

    def test_healthz_fails(self):
        self.assertEqual(self._url(1, {"code": "SA-PORTAL-41", "status": "pass", "observed": "x"}), "FAIL  /healthz failed (SA-PORTAL-40)")

    def test_no_public_url(self):
        got = self._url(0, {"code": "SA-PORTAL-41", "status": "skip", "observed": "portal_public_url empty"})
        self.assertEqual(got, "SKIP  SA-PORTAL-41: portal_public_url empty")


if __name__ == "__main__":
    unittest.main()
