#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.167.0: Chrome CDP tests for /portal/demands (Register, Board, Detail) at 1280 & 800, light & dark.

Set DEMANDS_SHOTS=/path/to/dir to save PNG screenshots for Demands and Ask ACT views.
"""
import base64
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
for _p in (FILES, os.path.join(ROOT, "plugins", "filter"), os.path.join(ROOT, "plugins", "module_utils"),
           os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import demands_store as ds  # noqa: E402
import site_portal as sp  # noqa: E402
from test_demands_store import make_docx  # noqa: E402
from render_field_148 import CdpClient, find_browser  # noqa: E402


def seed_demo(store):
    cn_alex = "RIVERA.ALEX.M.1234567890"
    samples = [
        ("DMNDN0001234", "Demand amendment workflow", "Intake", "", "High", cn_alex, "Map intake handoffs", "2026-12-09", "Governance", "Submitted"),
        ("DMNDN0001235", "Edge telemetry consolidation", "Intake", "", "Medium", "M. Patel", "Confirm collection scope", "2026-12-13", "Infrastructure", "Draft"),
        ("DMNDN0001236", "PQC migration roadmap", "TAP drafting", "TAP drafting", "High", cn_alex, "Validate pilot scope", "2026-12-14", "Cybersecurity", "Screening"),
        ("DMNDN0001237", "Shared analytics workspace", "Intake", "", "Low", "J. Chen", "Identify data stewards", "2026-12-15", "Data services", "Submitted"),
        ("DMNDN0001238", "Storage lifecycle refresh", "First look", "First look", "High", "S. Ellis", "Review capacity forecast", "2026-12-09", "Infrastructure", "Screening"),
        ("DMNDN0001239", "Service identity inventory", "First look", "First look", "Medium", "J. Chen", "Confirm service owners", "2026-12-17", "Cybersecurity", "Qualified"),
        ("DMNDN0001240", "Remote access modernization", "First look", "", "Medium", "M. Patel", "Review access patterns", "2026-12-18", "Network services", "On hold"),
        ("DMNDN0001241", "Backup isolation design", "TAP drafting", "TAP drafting", "High", "S. Ellis", "Price recovery options", "2026-12-15", "Infrastructure", "Screening"),
        ("DMNDN0001242", "Data exchange gateway", "TAP review", "TAP review", "High", cn_alex, "Resolve review comments", "2026-12-16", "Data services", "Qualified"),
        ("DMNDN0001243", "Campus routing refresh", "Presented", "Presented", "Medium", "M. Patel", "Record panel feedback", "2026-12-17", "Network services", "Qualified"),
        ("DMNDN0001244", "Platform observability", "Funded", "Presented", "Low", "J. Chen", "Hand off to delivery", "2026-12-18", "Infrastructure", "Approved"),
        ("DMNDN0001245", "Legacy archive relocation", "Closed", "Presented", "Low", "S. Ellis", "File closure memo", "2026-12-19", "Data services", "Completed"),
    ]
    sn_recs_1 = []
    sn_recs_2 = []
    for i, (num, title, stage, ea_step, pri, lead, nxt, due, portfolio, sn_state) in enumerate(samples):
        store.create_demand({
            "number": num, "title": title, "stage": "Intake", "priority": pri,
            "ea_lead": lead, "next_step": nxt, "next_step_date": due,
            "tags": [portfolio.split()[0]],
        }, "S. Ellis")
        if stage != "Intake":
            idx = ds.STAGES.index(stage)
            for s in ds.STAGES[1 : idx + 1]:
                store.move_stage(num, s, lead)
        if ea_step:
            store.apply_sn_snapshots(
                [{"number": num, "short_description": title, "state": "Screening"}],
                sn_url="https://sn.corp.example.mil", interval_minutes=15, read_at="2026-12-11T09:00:00Z",
            )
            eidx = ds.EA_STEPS.index(ea_step)
            for es in ds.EA_STEPS[: eidx + 1]:
                store.move_ea_step(num, es, lead if es == ea_step else "S. Ellis")
        sid = "%032x" % (0x12340000 + i)
        base_sn = {
            "number": num, "short_description": title, "state": "Submitted" if i == 2 else sn_state,
            "description": (
                "Line one of the PQC demand description with <script>alert(1)</script> plain text.\n"
                "Line two explains the SITEA pilot scope and key milestones for post-quantum readiness.\n"
                + ("Detailed requirements for certificate inventory, TLS interoperability, and vendor timelines. " * 6)
                if num == "DMNDN0001236"
                else ""
            ),
            "requested_by": "S. Ellis", "portfolio": portfolio, "business_unit": "SITEA",
            "opened_at": "2026-11-18", "due_date": due, "assignment_group": "Enterprise architecture",
            "sys_id": sid, "sys_updated_on": "2026-12-10 09:00:00",
            "extra_fields": (
                [
                    {"field": "category", "label": "Category", "value": "Strategic"},
                    {"field": "demand_manager", "label": "Demand manager", "value": "J. Chen"},
                    {"field": "approved_start_date", "label": "Approved start", "value": "2027-01-15"},
                    {"field": "u_arb_due_date", "label": "ARB due date", "value": "2026-12-01"},
                    {"field": "u_intake_due", "label": "Intake review due", "value": "2026-12-28"},
                ]
                if num == "DMNDN0001236"
                else []
            ),
        }
        sn_recs_1.append(dict(base_sn))
        rec2 = dict(base_sn)
        rec2["state"] = sn_state
        sn_recs_2.append(rec2)

    store.apply_sn_snapshots(sn_recs_1, sn_url="https://sn.corp.example.mil", interval_minutes=15, read_at="2026-12-11T09:27:00Z")
    store.apply_sn_snapshots(sn_recs_2, sn_url="https://sn.corp.example.mil", interval_minutes=15, read_at="2026-12-11T09:42:00Z")

    # Upload 2 TAP revisions for DMNDN0001236 with headings + paragraphs + table
    tap1 = make_docx(paragraphs=[("Heading1", "Overview"), "Initial PQC migration intake for SITEA."])
    tap2 = make_docx(
        paragraphs=[
            ("Heading1", "Overview"),
            "Sequence the transition to post-quantum cryptography across SITEA services. Start with a bounded pilot to establish interoperability and effort.",
            ("Heading2", "Risks"),
            "Legacy clients may reject updated certificate chains. Confirm compatibility before expanding the pilot.",
            ("Heading2", "Cost / ROM"),
            "$45k-$65k for discovery, pilot integration and testing. License costs still need confirmation.",
            ("Heading2", "Open questions"),
            "Which clients require compatibility testing? Does the current agreement cover license changes?",
        ],
        tables=[[
            ["Phase", "Scope", "Target"],
            ["Pilot", "Two internal services", "Q1"],
            ["Rollout", "SITEA core services", "Q3"],
        ]],
    )
    store.upload_tap(tap1, "DMNDN0001236_PQC_Migration_v1.docx", "S. Ellis", note="Intake summary")
    store.upload_tap(tap2, "DMNDN0001236_PQC_Migration_v2.docx", cn_alex, note="Pilot scope confirmed")

    # Messages (with rich-text formatting + XSS test string), reply, @mention, attachment with label, decision on DMNDN0001236
    att = {"filename": "Scope_diagram.svg", "content_type": "image/svg+xml", "label": "auto",
           "data_b64": base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'/>").decode("ascii")}
    _, m1 = store.add_message("DMNDN0001236", "The certificate inventory is ready. @Alex Rivera, can we keep the first pilot to **internal services**?", "J. Chen", attachment=att)
    _, m2 = store.add_message("DMNDN0001236", "Agreed. Use **two internal services** for the pilot and see [policy](https://corp.example.mil/pqc) [bad](javascript:alert(1)).", cn_alex, parent_id=m1["id"])
    store.add_decision("DMNDN0001236", "Limit the pilot to two internal services.", cn_alex, source_message_id=m2["id"])
    store.add_message("DMNDN0001236", "@Alex Rivera I attached the planning quote for the ROM. <script>window.__xss=1</script>", "M. Patel")
    store.add_attachment("DMNDN0001236", b"quote-pdf-bytes", "Planning_quote.pdf", "J. Chen", content_type="application/pdf", label="auto")

    # Seed ServiceNow attachments (a TAP-named .docx, a removed .pdf, and an over-cap metadata-only .zip) on DMNDN0001236
    sn_docx = make_docx(paragraphs=[("Heading1", "SN Attachment TAP"), "Promoted from ServiceNow attachment."])
    import hashlib
    def _seed_sn_atts(conn, cur, is_sq):
        cur.execute(
            "INSERT INTO demand_attachments (demand_number, message_id, file_name, content_type, size_bytes, "
            "sha256, file_bytes, uploaded_by, uploaded_at, source, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at, label) "
            "VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, 'servicenow', ?, ?, ?, '', '', 'TAP')",
            (
                "DMNDN0001236", "SN_PQC_TAP_Draft.docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                len(sn_docx), hashlib.sha256(sn_docx).hexdigest(), sn_docx,
                "S. Ellis", "2026-12-10T08:00:00Z", "11111111111111111111111111111111", "h1", "2026-12-10 08:00:00",
            ),
        )
        cur.execute(
            "INSERT INTO demand_attachments (demand_number, message_id, file_name, content_type, size_bytes, "
            "sha256, file_bytes, uploaded_by, uploaded_at, source, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at, label) "
            "VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, 'servicenow', ?, ?, ?, '', ?, 'Other')",
            (
                "DMNDN0001236", "Old_Notes.pdf", "application/pdf", 16,
                hashlib.sha256(b"%PDF-1.4\nremoved").hexdigest(), b"%PDF-1.4\nremoved",
                "J. Chen", "2026-12-09T11:00:00Z", "22222222222222222222222222222222", "h2", "2026-12-09 11:00:00",
                "2026-12-11T09:42:00Z",
            ),
        )
        cur.execute(
            "INSERT INTO demand_attachments (demand_number, message_id, file_name, content_type, size_bytes, "
            "sha256, file_bytes, uploaded_by, uploaded_at, source, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at, label) "
            "VALUES (?, NULL, ?, ?, ?, '', ?, ?, ?, 'servicenow', ?, ?, ?, ?, '', 'Other')",
            (
                "DMNDN0001236", "Oversized_Bundle.zip", "application/zip", 15 * 1024 * 1024,
                b"", "M. Patel", "2026-12-09T12:00:00Z", "33333333333333333333333333333333", "h3", "2026-12-09 12:00:00",
                "Exceeds 10 MB per-file limit (metadata only)",
            ),
        )
        conn.commit()
    store._run(_seed_sn_atts)
    num = "DMNDN0001234"
    data = store.act_input(num)
    sources = dict(read=["TAP v1 by Alex Rivera 2026-12-11", "ServiceNow description read 09:42", "pilot.csv"],
                   unread=["diagram.png - not read (picture)"], rev=0,
                   description_hash=ds.act_digest([data["title"], data["description"]]))
    rid = store.start_review(num, 123, data["input_hash"], sources, cn_alex)
    store.finish_review(num, rid, "ACT", dict(
        summary="The amendment pilot covers SITEA. Jo Chen will confirm the target date.",
        fields=[dict(field="Scope", suggest="Pilot the intake handoff at SITEA.", evidence_quote="Pilot at SITEA",
                     evidence_ref="TAP 3.2 Scope"),
                dict(field="Dependencies", suggest="Intake approval", evidence_quote="Approval before pilot",
                     evidence_ref="pilot.csv")],
        gaps=[dict(title="Date", detail="When does the pilot start?", ref="TAP 3.2")],
        risks=[dict(title="Scheduling", severity="medium", detail="The target date is still open.", ref="TAP 3.2")]))



class TestDemandsChrome(unittest.TestCase):
    def test_register_board_detail_responsive_and_themes(self):
        browser = find_browser()
        if not browser:
            self.skipTest("Chrome unavailable")

        tmp = tempfile.mkdtemp(prefix="dm-chrome-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        db_path = os.path.join(tmp, "demands.sqlite")
        act_file = os.path.join(tmp, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        store = ds.DemandsStore(lambda: sqlite3.connect(db_path), default_sn_url="https://sn.corp.example.mil")
        ok, err = store.ensure_schema()
        self.assertTrue(ok, err)
        seed_demo(store)

        env = {
            "PORTAL_LISTEN": "127.0.0.1:0",
            "PORTAL_DATA": tmp,
            "PORTAL_REPORTS": tmp,
            "PORTAL_ACTIONS": act_file,
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "GENAI_KEY": "test",
            "PORTAL_SITE": "SITEA",
            "PORTAL_TITLE": "Site portal",
            "PORTAL_PATH": "/portal/",
            "PORTAL_ADMINS": json.dumps(["RIVERA.ALEX.M.1234567890"]),
            "PORTAL_DEMANDS": "1",
            "PORTAL_NETAPP": "0",
            "PORTAL_AD": "0",
            "PORTAL_WALL": "0",
            "PORTAL_OPERATIONS": "0",
        }
        cfg = sp.Config(env)
        cfg.depth = "lifted"
        cfg.ask_act.act = os.path.join(tmp, "fake_act.py")
        with open(cfg.ask_act.act, "w", encoding="utf-8") as fh:
            fh.write("""import json, re, sys, time
text = sys.stdin.read()
if "slow" in text.partition("\\n\\n")[0].lower():
    time.sleep(4)
sections = re.findall(r"(?m)^S:(fields|tap|discussion|review)$", text)
answer = ("The TAP needs a rollback owner [S:%s]. Review the acceptance criteria with the team." % sections[0]
          if sections else "Review the failed job first [R1]. Check the execution environment before retrying.")
if "Rewrite the supplied EA comment" in sys.argv[-1]:
    answer = "Please review the two services."
with open(sys.argv[sys.argv.index("--result-file") + 1], "w") as result:
    json.dump({"summary": answer}, result)
""")
        with open(os.path.join(tmp, "health.html"), "w", encoding="utf-8") as fh:
            fh.write("""<!doctype html><html data-look="ops"><head><title>AAP health</title>
<link rel="stylesheet" href="/portal/static/portal.css"></head><body>
<main><header><h1>AAP health</h1></header>
<table><thead><tr><th>Job</th><th>Status</th></tr></thead>
<tbody><tr><td>RHEL patch<details><summary>Evidence</summary>Image unavailable</details></td>
<td>Failed</td></tr><tr><td>Inventory sync</td><td>Passed</td></tr></tbody></table>
</main></body></html>""")
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        app_handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), demands_db=store)
        app_srv = ThreadingHTTPServer(("127.0.0.1", 0), app_handler)
        app_port = app_srv.server_address[1]
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (app_srv.shutdown(), app_srv.server_close()))

        # Local proxy simulating nginx (/portal/ prefix + client cert headers)
        posted = []

        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _fwd(self):
                backend_path = self.path[7:] if self.path.startswith("/portal") else self.path
                if not backend_path:
                    backend_path = "/"
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else None
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=RIVERA.ALEX.M.1234567890,OU=EA,O=SITEA,C=US",
                    "Host": "127.0.0.1:%d" % app_port,
                }
                if self.headers.get("Content-Type"):
                    hdrs["Content-Type"] = self.headers["Content-Type"]
                if self.headers.get("X-Portal-Token"):
                    hdrs["X-Portal-Token"] = self.headers["X-Portal-Token"]
                if self.command == "POST":
                    if backend_path.endswith("/messages"):
                        posted.append(backend_path)
                    hdrs["Origin"] = "https://127.0.0.1:%d" % app_port
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (app_port, backend_path),
                                             data=body, headers=hdrs, method=self.command)
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        self.send_response(r.status)
                        for k, v in r.headers.items():
                            if k.lower() in ("content-type", "cache-control", "content-disposition", "x-content-type-options"):
                                self.send_header(k, v)
                        # Forward live status events before the answer is ready.
                        if r.headers.get_content_type() == "text/event-stream":
                            self.end_headers()
                            while chunk := r.read1(8192):
                                self.wfile.write(chunk)
                            return
                        raw = r.read()
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as e:
                    raw = e.read()
                    self.send_response(e.code)
                    self.send_header("Content-Type", e.headers.get("Content-Type", "application/json"))
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            do_GET = _fwd
            do_POST = _fwd

        px_srv = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        px_port = px_srv.server_address[1]
        threading.Thread(target=px_srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (px_srv.shutdown(), px_srv.server_close()))

        shots_dir = os.environ.get("DEMANDS_SHOTS", "").strip()
        if shots_dir:
            os.makedirs(shots_dir, exist_ok=True)

        cdp = CdpClient(browser)
        self.addCleanup(cdp.close)

        def check_layout(label, width, theme):
            cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
            cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
            cdp.wait_js("document.fonts.status === 'loaded'")
            overflow = cdp.js("""(() => {
              const docOver = document.documentElement.scrollWidth - window.innerWidth;
              const inner = [];
              for (const el of document.querySelectorAll('dialog[open].dm-wide, .dm-pub, .dm-pubhist, #ask-panel, #ask-panel *, .ask-trigger, #demands-app, #demands-app section, .dm-pages, .dm-pages div, .dm-controls, .dm-controls .dm-tabs, .dm-switch, .dm-review-steps, .dm-card, .dm-chips, .dm-matches, .dm-options, #demands-app table, #demands-app .dm-board, #demands-app .dm-lane, #demands-app .dm-cover, #demands-app .dm-workflow, #demands-app .dm-snbar, #demands-app .dm-eatrack, #demands-app .dm-routing, #demands-app .dm-bodygrid, #demands-app .dm-tabcontent, #demands-app .dm-table td:last-child, #demands-app .dm-act-table td, #demands-app .dm-records .dm-tabs, .dm-lblfilter, .dm-artifact, .dm-fzbar, .dm-fzcard, .dm-fzside, .dm-fzdiff, .dm-fzsent pre')) {
                if (!el.clientWidth) continue;
                const diff = el.scrollWidth - el.clientWidth;
                if (diff > 2) inner.push(el.className + ':' + diff);
              }
              return { docOver, inner };
            })()""")
            self.assertLessEqual(overflow["docOver"], 1, "%s %dx900 %s page overflow: %s" % (label, width, theme, overflow))
            self.assertEqual(overflow["inner"], [], "%s %dx900 %s inner overflow: %s" % (label, width, theme, overflow))
            if label in ("register", "detail") and width == 1280:
                self.assertTrue(cdp.js("""(() => {
                  const app = document.querySelector('#demands-app'), main = app.closest('main');
                  const css = getComputedStyle(main);
                  return Math.abs(main.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight)
                                  - app.getBoundingClientRect().width) <= 2;
                })()"""))
            if label == "detail":
                self.assertEqual(cdp.js("""new Set([...document.querySelectorAll('.dm-lblfilter button:not(.dm-lbl-all)')]
                    .map(el => getComputedStyle(el).backgroundColor)).size"""), 5)
            if shots_dir:
                png = cdp.call("Page.captureScreenshot", format="png")["data"]
                name = "askact-off.png" if label == "askact-off" else "%s-%d-%s.png" % (label, width, theme)
                out_path = os.path.join(shots_dir, name)
                with open(out_path, "wb") as fh:
                    fh.write(base64.b64decode(png))

        base = "http://127.0.0.1:%d/portal/demands" % px_port
        views = [
            ("register", base, "!!document.querySelector('#demands-app .dm-table tbody tr')"),
            ("board", base + "?view=board", "document.querySelectorAll('#demands-app .dm-lane').length === 6"),
            ("search-register", base + "?q=1236&portfolio=Cybersecurity&filter=Mine&sort=title&dir=desc",
             "!!document.querySelector('.dm-table .dm-why')"),
            ("search-board", base + "?view=board&q=1236&portfolio=Cybersecurity&filter=Mine&sort=title&dir=desc",
             "!!document.querySelector('.dm-board .dm-why')"),
            ("act", base + "?view=detail&id=DMNDN0001234", "!!document.querySelector('.dm-act-table')"),
            ("detail", base + "?view=detail&id=DMNDN0001236", "!!document.querySelector('#demands-app .dm-snbar')"),
        ]
        for label, url, ready_js in views:
            cdp.go(url)
            if label == "act":
                # user 12/12: ACT review is a helper tab - Artifacts opens first, ACT review is third, never auto-selected
                self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-records .dm-tabs .dm-active')"))
                self.assertEqual(cdp.js("document.querySelector('.dm-records .dm-tabs .dm-active').textContent.trim()"), "Artifacts")
                self.assertEqual(cdp.js("[...document.querySelectorAll('.dm-records .dm-tabs button')].map(b => b.childNodes[0].textContent.trim())"),
                                 ["Artifacts", "Activity", "ACT review", "ServiceNow"])
                cdp.js("document.querySelector('[data-act=\"tab/ACT review\"]').click()")
            self.assertTrue(cdp.wait_js(ready_js), "View %s did not render" % label)
            for width in (1280, 800):
                for theme in ("light", "dark"):
                    if label == "act":
                        cdp.js("document.querySelector('.dm-records').scrollIntoView()")
                    check_layout(label, width, theme)
            if label.startswith("search-"):
                self.assertEqual(cdp.js("document.querySelector('.dm-matches a').textContent"), "Open DMNDN0001236")
                self.assertEqual(cdp.js("Array.from(document.querySelectorAll('.dm-controls [data-act^=filter]'), "
                                        "b => b.textContent)"),
                                 ["All (1)", "Mine (1)", "Needs first look (0)", "Stale over 14 days (0)"])
                cdp.js("document.querySelector('.dm-matches a').click()")
                self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-cover')"))
                cdp.js("history.back()")
                self.assertTrue(cdp.wait_js(ready_js))
                self.assertEqual(cdp.js("location.href"), url + "&page=1&size=25")
                self.assertEqual(cdp.js("document.querySelector('#dm-q').value"), "1236")
                cdp.js("document.querySelector('.dm-chips [data-act=clear-all]').click()")
                self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-filters') && !document.querySelector('.dm-chips')"))
            if label == "register":
                self.assertTrue(cdp.js("[...document.querySelectorAll('.dm-table th')].some(x => x.innerText === 'ACT')"))
                self.assertIn("Ready", cdp.js("document.querySelector('.dm-table').innerText"))
            if label == "act":
                self.assertTrue(cdp.js("""(() => {
                  document.querySelector('[data-act="act-ask/0"]').click();
                  const box = document.getElementById('dm-body'), sel = getSelection();
                  return document.activeElement === box && box.querySelector('blockquote').textContent ===
                    'ACT review - TAP 3.2: Date When does the pilot start?' &&
                    box.lastChild.innerHTML === '<br>' && sel.anchorNode === box.lastChild &&
                    sel.anchorOffset === 0 && sel.isCollapsed;
                })()"""))

        # Verify Round 3 detail (servicenow_with_ea_steps default): compact heading size, 6 SN chevrons,
        # EA sub-steps under Screening+Qualified, Move to TAP review button, rich-text + XSS, disabled publish
        cdp.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")
        h1_size = cdp.js("parseFloat(getComputedStyle(document.querySelector('#demands-app .dm-cover h1')).fontSize)")
        self.assertLessEqual(h1_size, 29.0, "Demand title should match other portal page headings (<=29px), got %s" % h1_size)
        txt = cdp.js("document.getElementById('demands-app').innerText")
        self.assertIn("PQC migration roadmap", txt)
        self.assertIn("TAP summary", txt)
        self.assertIn("Pinned decision", txt)
        self.assertIn("Limit the pilot to two internal services.", txt)
        self.assertIn("Open in ServiceNow", txt)
        self.assertIn("From ServiceNow, read", txt)
        self.assertIn("EA sub-steps", txt)
        # Display name formatting: RIVERA.ALEX.M.1234567890 renders as Alex Rivera, never raw CN
        self.assertIn("Alex Rivera", txt)
        self.assertNotIn("RIVERA.ALEX.M.1234567890", txt)
        # Rich-text + XSS: no script ran, safe link has rel=noopener noreferrer, javascript: link not rendered as <a>
        self.assertIsNone(cdp.js("window.__xss || null"))
        rich_check = cdp.js("""(() => {
          const strongs = [...document.querySelectorAll('#discussion .dm-rich strong')].map(e => e.textContent);
          const links = [...document.querySelectorAll('#discussion .dm-rich a')].map(a => ({href: a.getAttribute('href'), rel: a.getAttribute('rel')}));
          return { strongs, links };
        })()""")
        self.assertTrue(any("two internal services" in s for s in rich_check["strongs"]))
        self.assertTrue(any(l["href"] == "https://corp.example.mil/pqc" and l["rel"] == "noopener noreferrer" for l in rich_check["links"]))
        self.assertFalse(any((l["href"] or "").lower().startswith("javascript:") for l in rich_check["links"]))
        # Publishing is opt-in
        pub_btn = cdp.js("""(() => {
          const b = document.querySelector('[data-act="publish"]');
          return { disabled: !!(b && b.disabled), title: b ? b.getAttribute('title') : '' };
        })()""")
        self.assertTrue(pub_btn["disabled"])
        self.assertEqual(pub_btn["title"], "Publishing is turned off by the site (demands_sn_publish)")
        cfg.demands_sn_publish = True
        sid = store._run(lambda conn, cur, sq: (cur.execute(store._q("SELECT sys_id FROM demand_sn_snapshots WHERE demand_number=%s", sq),
                                                            ("DMNDN0001236",)), cur.fetchone()[0])[1])
        code, out = store.publish_launch(dict(number="DMNDN0001236", note="Approved scope", state_from="", state_to="", items=[],
                                              sn_sys_id=sid), "Alex Rivera", lambda pid: (201, {"job": 134}))
        self.assertEqual(code, 201, out)
        cdp.go(url + "&publish=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-act=publish]:enabled')"))
        cdp.js("document.querySelector('[data-act=publish]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('dialog[open] #dm-pub-note')"))
        self.assertIn("State not sent", cdp.js("document.querySelector('#dm-pub-form').innerText"))
        for width in (800, 1280):
            for theme in ("dark", "light"):
                check_layout("publish", width, theme)
        cdp.js("""document.querySelector('dialog').close(); document.querySelector('[data-act="tab/ServiceNow"]').click()""")
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-pubhist li').innerText.includes('Job #134')"))
        for width in (800, 1280):
            check_layout("publish-history", width, "light")
        cdp.js("""document.querySelector('[data-act="tab/Artifacts"]').click()""")
        # Chevrons + EA sub-step click: Move to TAP review advances EA sub-step and logs it
        sn_check = cdp.js("""(() => {
          const items = [...document.querySelectorAll('.dm-snbar li')].map(li => ({text: li.innerText.trim(), cls: li.className}));
          const eaBtn = document.querySelector('[data-act="advance-ea"]');
          return { items, eaBtnText: eaBtn ? eaBtn.innerText.trim() : '' };
        })()""")
        self.assertEqual(len(sn_check["items"]), 6)
        self.assertEqual(sn_check["items"][2]["cls"], "dm-here")
        self.assertIn("Screening", sn_check["items"][2]["text"])
        self.assertIn("✓", sn_check["items"][0]["text"])
        self.assertEqual(sn_check["eaBtnText"], "Move to TAP review")
        cdp.js("document.querySelector('[data-act=\"advance-ea\"]').click()")
        self.assertTrue(cdp.wait_js("(document.querySelector('[data-act=\"advance-ea\"]') || {}).innerText === 'Move to Presented'"))
        # Open TAP summary panel in right rail and verify TAP table
        cdp.js("document.querySelector('.dm-tap summary').click()")
        self.assertTrue(cdp.js("!!document.querySelector('#demands-app .dm-taptbl')"))
        # Title block has 5 fields; due-date extra fields appear under Next step (overdue in red)
        tb_info = cdp.js("""(() => {
          const fields = [...document.querySelectorAll('.dm-titleblock .dm-field')];
          const nextField = fields.find(f => (f.querySelector('small') || {}).textContent === 'Next step');
          const dueLines = nextField ? [...nextField.querySelectorAll('.dm-next-due')].map(el => ({
            text: el.innerText.trim(),
            red: !!el.querySelector('time.dm-red')
          })) : [];
          return {
            count: fields.length,
            routeHead: document.querySelector('.dm-routehead').innerText,
            dueLines
          };
        })()""")
        self.assertEqual(tb_info["count"], 5)
        self.assertIn("From ServiceNow, read", tb_info["routeHead"])
        self.assertEqual(len(tb_info["dueLines"]), 2)
        self.assertTrue(any("ARB due date" in x["text"] and x["red"] for x in tb_info["dueLines"]))
        self.assertTrue(any("Intake review due" in x["text"] and not x["red"] for x in tb_info["dueLines"]))
        # Keyboard focus check
        cdp.js("document.querySelector('#demands-app button').focus()")
        has_focus_rule = cdp.js("""(() => {
          for (const s of document.styleSheets) {
            try {
              for (const r of s.cssRules) {
                if (r.selectorText && r.selectorText.includes(':focus-visible') && r.cssText.includes('outline')) return true;
              }
            } catch (e) {}
          }
          return false;
        })()""")
        self.assertTrue(has_focus_rule)
        # Artifacts tab: coloured chips, filter by label, From ServiceNow tag, removed tag, over-cap note, Use as TAP
        art_txt = cdp.js("document.querySelector('.dm-records').innerText")
        for expected in ("From ServiceNow", "SN_PQC_TAP_Draft.docx", "removed in ServiceNow", "Oversized_Bundle.zip", "Exceeds 10 MB", "Download", "Use as TAP"):
            self.assertIn(expected, art_txt)
        for name in ("tap", "diagram", "quote"):
            self.assertTrue(cdp.js("!!document.querySelector('.dm-artifact .dm-lbl-%s')" % name))
        self.assertIn("quote", cdp.js("document.querySelector('.dm-artifact .dm-lbl-quote .dm-auto').parentElement.title"))
        self.assertEqual(cdp.js("document.querySelector('.dm-lblfilter .dm-lbl-quote b').textContent"), "1")
        self.assertEqual(cdp.js("document.querySelector('.dm-lblfilter .dm-lbl-all b').textContent"), "5")
        cdp.js("document.querySelector('.dm-lblfilter .dm-lbl-quote').click()")
        self.assertIn("Planning_quote.pdf", cdp.js("document.querySelector('.dm-records').innerText"))
        self.assertNotIn("Scope_diagram.svg", cdp.js("document.querySelector('.dm-records').innerText"))
        cdp.js("document.querySelector('.dm-lblfilter .dm-lbl-all').click()")

        # A suggestion remains private until the writer explicitly posts a message.
        cdp.js("""(() => {
          const ed = document.querySelector('#dm-body');
          ed.innerText = 'hey check the two services';
          ed.focus();
          ed.dispatchEvent(new KeyboardEvent('keydown', {code:'KeyF', altKey:true, bubbles:true}));
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-fzdiff del') && !!document.querySelector('.dm-fzdiff ins')"))
        cdp.js("document.querySelector('.dm-fzsent summary').click()")
        self.assertIn("two services", cdp.js("document.querySelector('.dm-fzsent pre').textContent"))
        cdp.js("document.querySelector('#dm-fzv-side').click()")
        self.assertTrue(cdp.js("!!document.querySelector('.dm-fzside')"))
        for width in (800, 1280):
            for theme in ("dark", "light"):
                check_layout("formalize", width, theme)
        cdp.js("""document.querySelector('[data-act="fz-discard"]').click()""")
        self.assertEqual(cdp.js("document.querySelector('#dm-body').innerText"), "hey check the two services")
        cdp.js("""document.querySelector('[data-act="fz-run"]').click()""")
        self.assertTrue(cdp.wait_js("""!!document.querySelector('[data-act="fz-accept"]')"""))
        cdp.js("""document.querySelector('[data-act="fz-accept"]').click()""")
        self.assertEqual(cdp.js("document.querySelector('#dm-body').innerText"), "Please review the two services.")
        self.assertTrue(cdp.js("document.querySelector('#dm-body').isContentEditable"))
        self.assertEqual(posted, [])
        # Click Use as TAP on SN_PQC_TAP_Draft.docx -> creates TAP v3
        cdp.js("document.querySelector('[data-act^=\"use-as-tap/\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-revisions').innerText.includes('from ServiceNow attachment SN_PQC_TAP_Draft.docx')"))
        self.assertIn("v3", cdp.js("document.querySelector('.dm-revisions').innerText"))
        # Switch to ServiceNow tab and verify synced fields + description
        cdp.js("document.querySelector('[data-act=\"tab/ServiceNow\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-records').innerText.includes('Enterprise architecture')"))
        sn_tab_txt = cdp.js("document.querySelector('.dm-records').innerText")
        for expected in ("Category", "Strategic", "Demand manager", "J. Chen", "Approved start", "ARB due date", "Intake review due", "Description", "Line two explains the SITEA pilot scope"):
            self.assertIn(expected, sn_tab_txt)
        # Verify description under title: truncated with Show full description toggle, plain text escaped
        desc_before = cdp.js("document.querySelector('.dm-desc').innerText")
        self.assertIn("<script>alert(1)</script>", desc_before)
        self.assertIn("\nLine two", desc_before)
        self.assertTrue(cdp.js("!!document.querySelector('[data-act=\"toggle-desc\"]')"))
        cdp.js("document.querySelector('[data-act=\"toggle-desc\"]').click()")
        desc_after = cdp.js("document.querySelector('.dm-desc').innerText")
        self.assertGreater(len(desc_after), len(desc_before))
        # Post a rich-text message via the contenteditable editor + toolbar
        cdp.js("""(() => {
          const ed = document.getElementById('dm-body');
          ed.innerHTML = 'Chrome <b>bold</b> comment @J. Chen';
          document.querySelector('#dm-compose button[type=submit]').click();
        })()""")
        self.assertTrue(cdp.wait_js("document.getElementById('demands-app').innerText.includes('Chrome bold comment')"))

        # Verify empty ServiceNow description shows "Description: not returned by ServiceNow (field access?)"
        cdp.go(base + "?view=detail&id=DMNDN0001235")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-act=\"tab/ServiceNow\"]')"))
        cdp.js("document.querySelector('[data-act=\"tab/ServiceNow\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-records').innerText.includes('not returned by ServiceNow (field access?)')"))

        # Verify unknown ServiceNow state (On hold on DMNDN0001240) renders red exception chip in detail
        cdp.go(base + "?view=detail&id=DMNDN0001240")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#demands-app .dm-exception')"))
        self.assertEqual(cdp.js("document.querySelector('#demands-app .dm-exception').innerText.trim()"), "On hold")

        # Verify board drag limits in servicenow_with_ea_steps:
        # Draft/Submitted/Approved/Completed cards are NOT draggable; Screening/Qualified ARE draggable;
        # dropping a Screening card onto a Qualified drop zone is ignored, while dropping onto a Screening zone works.
        cdp.go(base + "?view=board")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#demands-app .dm-lane').length === 6"))
        board_info = cdp.js("""(() => {
          const draftCard = document.querySelector('.dm-lane[data-state="Draft"] .dm-card');
          const scrCard = document.querySelector('.dm-lane[data-state="Screening"] .dm-card[data-id="DMNDN0001238"]');
          const exChip = document.querySelector('.dm-exceptions .dm-exception');
          return {
            draftDrag: draftCard ? draftCard.getAttribute('draggable') : null,
            draftHandle: !!(draftCard && draftCard.querySelector('.dm-handle')),
            scrDrag: scrCard ? scrCard.getAttribute('draggable') : null,
            scrHandle: !!(scrCard && scrCard.querySelector('.dm-handle')),
            exText: exChip ? exChip.innerText.trim() : '',
            zonesCount: document.querySelectorAll('.dm-zone').length
          };
        })()""")
        self.assertEqual(board_info["draftDrag"], "false")
        self.assertFalse(board_info["draftHandle"])
        self.assertEqual(board_info["scrDrag"], "true")
        self.assertTrue(board_info["scrHandle"])
        self.assertEqual(board_info["exText"], "On hold")
        self.assertEqual(board_info["zonesCount"], 8)

        # Simulate cross-column drop (Screening card DMNDN0001238 -> Qualified zone "Presented"): must NOT change step
        cdp.js("""(() => {
          const dt = new DataTransfer();
          const card = document.querySelector('.dm-card[data-id="DMNDN0001238"]');
          const qZone = document.querySelector('.dm-lane[data-state="Qualified"] .dm-zone[data-step="Presented"]');
          card.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
          qZone.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt}));
          qZone.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt}));
          card.dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer: dt}));
        })()""")
        self.assertEqual(store.get_demand("DMNDN0001238")["demand"]["ea_step"], "First look")

        # Simulate same-column drop (Screening card DMNDN0001238 -> Screening zone "TAP drafting"): MUST update step
        cdp.js("""(() => {
          const dt = new DataTransfer();
          const card = document.querySelector('.dm-card[data-id="DMNDN0001238"]');
          const sZone = document.querySelector('.dm-lane[data-state="Screening"] .dm-zone[data-step="TAP drafting"]');
          card.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
          sZone.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt}));
          sZone.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt}));
          card.dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer: dt}));
        })()""")
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-card[data-id=\"DMNDN0001238\"] .dm-subchip')?.innerText.trim() === 'TAP drafting'"))
        self.assertEqual(store.get_demand("DMNDN0001238")["demand"]["ea_step"], "TAP drafting")

        # Verify register header renders "Imported from ServiceNow: ...", chevron dots + "Screening · TAP review", and On hold chip
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("UPDATE demand_sync_meta SET import_label = ? WHERE id = 1", ("Enterprise architecture, Cloud Platform",))
            conn.commit()
        finally:
            conn.close()
        cdp.go(base)
        self.assertTrue(cdp.wait_js("document.getElementById('demands-app').innerText.includes('Imported from ServiceNow: Enterprise architecture, Cloud Platform.')"))
        reg_txt = cdp.js("document.querySelector('#demands-app .dm-table').innerText")
        self.assertIn("Screening · TAP review", reg_txt)
        self.assertIn("On hold", reg_txt)
        self.assertIn("Alex Rivera", reg_txt)
        self.assertNotIn("RIVERA.ALEX.M.1234567890", reg_txt)

        # 1.168.0: demands_stage_colors - portal = a colour per stage, servicenow = ServiceNow's blue / green / grey
        colors = """(() => [...document.querySelectorAll('#demands-app .dm-snbar li')].map(li => getComputedStyle(li).backgroundColor))()"""
        cdp.go(base + "?view=detail&id=DMNDN0001236")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#demands-app .dm-snbar li.dm-here')"))
        portal_bg = cdp.js(colors)
        self.assertEqual(cdp.js("document.querySelectorAll('#demands-app .dm-snbar.dm-sncolors').length"), 0)
        cfg.demands_stage_colors = "servicenow"
        cdp.go(base + "?view=detail&id=DMNDN0001236")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#demands-app .dm-snbar.dm-sncolors')"))
        sn_bg = cdp.js(colors)
        self.assertIn("rgb(11, 110, 197)", sn_bg)                    # the current stage in ServiceNow blue
        self.assertNotEqual(portal_bg, sn_bg)
        self.assertGreater(len(set(portal_bg)), 3)                  # portal: the stages differ in colour
        check_layout("sn-colors-detail", 1280, "light")
        check_layout("sn-colors-detail", 1280, "dark")
        cfg.demands_stage_colors = "portal"

        # Verify the other two demands_stage_view modes: servicenow_only and both
        cfg.demands_stage_view = "servicenow_only"
        cdp.go(base + "?view=detail&id=DMNDN0001236")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#demands-app .dm-snbar')"))
        self.assertEqual(cdp.js("document.querySelectorAll('#demands-app .dm-eatrack').length"), 0)
        self.assertEqual(cdp.js("document.querySelectorAll('#demands-app [data-act=\"advance-ea\"]').length"), 0)
        check_layout("sn-only-detail", 1280, "light")
        cdp.go(base + "?view=board")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#demands-app .dm-lane').length === 6"))
        self.assertEqual(cdp.js("document.querySelectorAll('#demands-app .dm-zone').length"), 0)
        self.assertEqual(cdp.js("document.querySelectorAll('#demands-app .dm-card[draggable=\"true\"]').length"), 0)
        check_layout("sn-only-board", 1280, "light")

        cfg.demands_stage_view = "both"
        cdp.go(base + "?view=detail&id=DMNDN0001236")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#demands-app .dm-snbar') && !!document.querySelector('#demands-app .dm-routing')"))
        both_order = cdp.js("""(() => {
          const sn = document.querySelector('#demands-app .dm-snbar').getBoundingClientRect().top;
          const rt = document.querySelector('#demands-app .dm-routing').getBoundingClientRect().top;
          return sn < rt;
        })()""")
        self.assertTrue(both_order, "In 'both' view, ServiceNow chevrons must appear above the portal routing track")
        check_layout("both-detail", 1280, "light")
        cdp.go(base + "?view=board")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#demands-app .dm-lane').length === 7"))
        check_layout("both-board", 1280, "light")

        # r3 fix #3: in 'both', 1-step drag moves immediately; >1-step drag asks confirmation ("Move from Intake to Closed?")
        cdp.js("""(() => {
          const dt = new DataTransfer();
          const card = document.querySelector('.dm-card[data-id="DMNDN0001234"]');
          const lane = document.querySelector('.dm-lane[data-stage="First look"]');
          card.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
          lane.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt}));
          lane.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt}));
          card.dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer: dt}));
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-lane[data-stage=\"First look\"] .dm-card[data-id=\"DMNDN0001234\"]')"))
        self.assertEqual(store.get_demand("DMNDN0001234")["demand"]["stage"], "First look")

        # Drag DMNDN0001235 from Intake -> Closed (>1 step): must prompt, not move until confirmed
        cdp.js("""(() => {
          const dt = new DataTransfer();
          const card = document.querySelector('.dm-card[data-id="DMNDN0001235"]');
          const lane = document.querySelector('.dm-lane[data-stage="Closed"]');
          card.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
          lane.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt}));
          lane.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt}));
          card.dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer: dt}));
        })()""")
        self.assertTrue(cdp.wait_js("document.getElementById('dm-dialog').open && document.getElementById('dm-dialog').innerText.includes('Move from Intake to Closed?')"))
        self.assertEqual(store.get_demand("DMNDN0001235")["demand"]["stage"], "Intake")
        # Confirm the big jump -> moves to Closed and logs
        cdp.js("document.querySelector('#dm-dialog button[type=\"submit\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-lane[data-stage=\"Closed\"] .dm-card[data-id=\"DMNDN0001235\"]')"))
        self.assertEqual(store.get_demand("DMNDN0001235")["demand"]["stage"], "Closed")

        # r3 fix #1 (board drop zones): configuring sn_states without Screening/Qualified gives 0 EA drop zones
        cfg.demands_stage_view = "servicenow_with_ea_steps"
        orig_states = list(cfg.demands_sn_states)
        cfg.demands_sn_states = ["Draft", "Approved", "Completed"]
        try:
            cdp.go(base + "?view=board")
            self.assertTrue(cdp.wait_js("document.querySelectorAll('#demands-app .dm-lane').length === 3"))
            self.assertEqual(cdp.js("document.querySelectorAll('#demands-app .dm-zone').length"), 0)
            self.assertEqual(cdp.js("document.querySelectorAll('#demands-app .dm-card[draggable=\"true\"]').length"), 0)
        finally:
            cfg.demands_sn_states = orig_states

        num = "DMNDN0000001"
        actor = "RIVERA.ALEX.M.1234567890"
        store.create_demand(dict(number=num, title="SITEA"), actor)
        store.job_states = lambda ids: {45: "waiting"}
        store.act_launch(num, actor, 45)
        cdp.go(base)
        self.assertTrue(cdp.wait_js("Array.from(document.querySelectorAll('.dm-table .dm-running')).some(t => t.textContent === 'Requested')"))
        cdp.go(base + "?view=detail&id=" + num)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-records .dm-tabs')"))
        cdp.js("""document.querySelector('[data-act="tab/ACT review"]').click()""")
        requested = "document.querySelector('.dm-review-steps [aria-current=step]')?.textContent === 'Waiting for AAP' && document.body.innerText.includes('by Alex Rivera')"
        self.assertTrue(cdp.wait_js(requested))
        tick = cdp.js("document.querySelector('[data-elapsed]').textContent")
        self.assertTrue(cdp.wait_js("document.querySelector('[data-elapsed]').textContent !== " + json.dumps(tick)))
        cdp.js("window.beforeReload = true")
        cdp.call("Page.reload")
        self.assertTrue(cdp.wait_js("!window.beforeReload && document.body && " + requested))
        self.assertEqual(cdp.js("document.documentElement.dataset.depth"), "2")
        self.assertTrue(cdp.js("parseFloat(getComputedStyle(document.querySelector('.dm-records .dm-tabs button')).paddingLeft) >= 10"))
        self.assertTrue(cdp.js("""getComputedStyle(document.querySelector('.dm-review-steps [aria-current=step] .ic-run')).animationName === 'spin' &&
          getComputedStyle(document.querySelector('.dm-review-bar')).animationName === 'stripe'"""))
        cdp.call("Emulation.setEmulatedMedia", features=[dict(name="prefers-reduced-motion", value="reduce")])
        self.assertTrue(cdp.js("""[...document.querySelectorAll('.dm-running .ic-run, .dm-review-bar')]
          .every(e => getComputedStyle(e).animationName === 'none') && document.querySelector('.dm-records .chip.s-run').innerText === 'Running' &&
          document.querySelector('.dm-review-steps [aria-current=step]').innerText === 'Waiting for AAP'"""))
        cdp.call("Emulation.setEmulatedMedia", features=[])
        store.job_states = lambda ids: {45: "running"}
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-review-steps [aria-current=step]')?.textContent === 'AAP job running'"))
        for label in ("act-requested", "act-running"):
            if label == "act-running":
                rid = store.start_review(num, 45, "hash", {}, actor)
                self.assertTrue(cdp.wait_js("document.querySelector('.dm-review-steps [aria-current=step]')?.textContent === 'ACT writing the draft'"))
            self.assertFalse(cdp.js("""!!document.querySelector('[data-act="act-run"]')"""))
            self.assertTrue(cdp.js("""document.querySelectorAll('.dm-review-steps li')[0].innerText.startsWith('✓') &&
                                      !!document.querySelector('.dm-records .dm-review-bar') &&
                                      !!document.querySelector('.dm-review-steps [aria-current=step] .ic-run') &&
                                      !!document.querySelector('.dm-records a[href="/portal/jobs/45"]')"""))
            cdp.js("document.querySelector('.dm-records').scrollIntoView()")
            for width in (1280, 800):
                for theme in ("light", "dark"):
                    check_layout(label, width, theme)
        cdp.go(base)
        self.assertTrue(cdp.wait_js("Array.from(document.querySelectorAll('.dm-table .dm-running')).some(t => t.textContent === 'Running')"))
        self.assertTrue(cdp.js("!!document.querySelector('.dm-table .dm-running .ic-run')"))
        for view in ("register", "board"):
            if view == "board":
                cdp.go(base + "?view=board&q=" + num)
                self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-card .dm-running .ic-run')"))
            for width in (1280, 800):
                for theme in ("light", "dark"):
                    check_layout("running-" + view, width, theme)
        store.finish_review(num, rid, "ACT", dict(summary="SITEA"))
        self.assertTrue(cdp.wait_js("document.getElementById('dm-notice').textContent === '✓ ACT Your draft is ready for DMNDN0000001'"))

        def ask(url, slow=False):
            cdp.go(url)
            self.assertTrue(cdp.wait_js("!!document.querySelector('.ask-trigger')"))
            cdp.js("document.querySelector('.ask-trigger').click()")
            if slow:
                cdp.js("""document.querySelector('#ask-panel textarea').value = 'slow: what needs fixing first?';
                          document.querySelector('.ask-write .ask-primary').click()""")
                asking = "document.querySelector('.ask-step .ask-caption')?.textContent.startsWith('Asking')"
                timer = "document.querySelector('.ask-progress .ask-timer')?.textContent"
                self.assertTrue(cdp.wait_js(asking))
                first = cdp.js(timer)
                self.assertTrue(cdp.wait_js(asking + " && " + timer + " >= '0:02' && " +
                                            timer + " !== " + json.dumps(first)))
                for width, theme in ((1280, "light"), (1280, "dark"), (800, "light")):
                    self.assertTrue(cdp.js(asking + " && !!document.querySelector('.ask-progress .ask-spinner')"))
                    check_layout("askact-running", width, theme)
            else:
                cdp.js("document.querySelector('.ask-prompts button').click()")
            self.assertTrue(cdp.wait_js("!!document.querySelector('.ask-refs button')"),
                            cdp.js("document.querySelector('#ask-panel').innerText"))
            self.assertTrue(cdp.js("document.querySelector('#ask-panel pre').textContent.includes('Question')"))

            self.assertTrue(cdp.js("document.querySelector('.ask-timing summary').textContent.startsWith('✓')"))
            self.assertTrue(cdp.js("!!document.querySelector('.ask-reply .ask-cite')"))
            for selector in (".ask-message", ".ask-reply"):
                answer = cdp.js("document.querySelector('%s').textContent" % selector)
                self.assertNotIn("[R", answer)
                self.assertNotIn("[S:", answer)

        report_url = base.replace("/demands", "/reports/health.html")
        ask(report_url, slow=True)
        self.assertTrue(cdp.js("document.querySelector('.ask-refs button').textContent.startsWith('Row 1 · ')"))
        self.assertEqual(cdp.js("document.querySelector('.ask-cite').textContent"), "R1")
        for theme in ("light", "dark"):
            check_layout("askact-report", 1280, theme)
        cdp.js("document.querySelector('.ask-refs button').click()")
        self.assertTrue(cdp.js("!!document.querySelector('tr.ask-highlight') && document.querySelector('#ask-panel').hidden"))
        cdp.js("document.querySelector('details summary').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.ask-row')"))
        cdp.js("document.querySelector('.ask-row').click()")
        self.assertTrue(cdp.js("document.querySelector('#ask-panel textarea').value.includes('R1')"))
        ask(base + "?view=detail&id=DMNDN0001234")
        check_layout("askact-demand", 800, "light")
        cdp.js("document.querySelector('.ask-actions .ask-link').click()")
        self.assertTrue(cdp.js("document.querySelector('#dm-body').innerText.includes('Ask ACT')"))

        cfg.act_enabled = False
        cdp.go(report_url)
        self.assertTrue(cdp.wait_js("!!document.querySelector('tbody tr')"))
        self.assertFalse(cdp.js("!!document.querySelector('.ask-trigger, #ask-panel')"))
        check_layout("askact-off", 1280, "light")
        cdp.go(base)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-table tbody tr')"))
        self.assertEqual(cdp.js("document.querySelectorAll('.dm-table thead th').length"), 7)
        self.assertFalse(cdp.js("document.querySelector('.dm-table thead').innerText.includes('ACT')"))
        check_layout("register-actoff", 800, "light")
        cdp.go(base + "?view=detail&id=DMNDN0001234")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-records .dm-tabs')"))
        self.assertFalse(cdp.js("""!!document.querySelector('[data-act="tab/ACT review"], [data-act="act-run"], [data-act="fz-run"]')"""))
        self.assertFalse(cdp.js("!!document.querySelector('.ask-trigger, #ask-panel')"))
        for width in (800, 1280):
            check_layout("demands-actoff", width, "light")

        records = [dict(number="DMNDN%07d" % (5000 + i), short_description="Paging sample",
                        state="Submitted" if i < 201 else "Screening") for i in range(228)]
        with sqlite3.connect(db_path) as conn:
            conn.executemany("INSERT INTO demands (number, title, tags_json, stage_history_json) "
                             "VALUES (?, 'Paging sample', '[]', '{}')", [(r["number"],) for r in records])
        store.apply_sn_snapshots(records)
        cdp.go(base + "?q=Paging&page=5&size=25")
        current = "document.querySelector('.dm-pages [aria-current]')?.textContent"
        self.assertTrue(cdp.wait_js(current + " === '5'"))
        self.assertIn("101-125 of 228", cdp.js("document.querySelector('.dm-pages').innerText"))
        for width in (800, 1280):
            for theme in ("light", "dark"):
                check_layout("pager", width, theme)
                self.assertTrue(cdp.js("document.querySelector('.dm-pages').clientHeight < 65"))
        cdp.js("""document.querySelector('[data-act="page/Next"]').click()""")
        self.assertTrue(cdp.wait_js(current + " === '6'"))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js(current + " === '5'"))
        cdp.js("""document.querySelector('[data-act="sort/title"]').click()""")
        self.assertTrue(cdp.wait_js(current + " === '1'"))
        cdp.js("""(() => {const s = document.querySelector('#dm-size'); s.value = '50';
                  s.dispatchEvent(new Event('change', {bubbles:true}));})()""")
        self.assertTrue(cdp.wait_js("document.querySelector('.dm-pages').innerText.includes('1-50 of 228')"))
        cdp.go(base + "?view=board&q=Paging")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.dm-more')"))
        self.assertFalse(cdp.js("!!document.querySelector('.dm-pages')"))
        self.assertEqual(cdp.js("document.querySelectorAll('.dm-lane .dm-card').length"), 50)
        for width in (800, 1280):
            for theme in ("light", "dark"):
                check_layout("board-pages", width, theme)
        link = """document.querySelector('[data-state="Submitted"] .dm-more')"""
        self.assertEqual(cdp.js(link + ".textContent"), "+ 176 more")
        cdp.js(link + ".click()")
        self.assertTrue(cdp.wait_js(current + " === '1'"))
        self.assertIn("sn_state=Submitted", cdp.js("location.search"))
        self.assertIn("1-50 of 201", cdp.js("document.querySelector('.dm-pages').innerText"))


if __name__ == "__main__":
    unittest.main()
