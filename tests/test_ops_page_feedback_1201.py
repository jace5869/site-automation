#!/usr/bin/env python3
"""1.201.0: Tests for the shared page-level Feedback button on every Operations page.

Covers:
  - HTML hooks on all 7 Operations pages (once each when feedback is on, none when off;
    feedback log link only for admins; strict CSP with no inline script/style).
  - POST /api/ops/feedback item_type="page" for each page key (canonical page title saved,
    shown in admin list/API/CSV with type filter "Page").
  - Narrow authorization per page (granted page -> 201, ungranted page -> 403,
    alert item_type requires ops right, disabled page -> 404, template-only snapshots viewer).
  - Refusals: unknown page key, missing/wrong CSRF token, 501-char comment, feedback off.
  - Existing VI & NetApp per-problem feedback (item_type="alert") keeps working.
  - Headless Chrome at 1280 and 800 on all 7 Operations pages (button visible in head,
    menu opens, Escape closes & restores focus, sending Wrong + comment saves row and
    updates button to "Feedback: wrong", zero horizontal scroll, zero JS errors;
    feedback off renders zero page feedback buttons).

Placeholders only (SITEA, SITEB, corp.example.mil, 192.0.2.x). No network calls.
"""
import copy
import csv
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")

sys.path[:0] = [
    os.path.join(ROOT, "plugins", "module_utils"),
    os.path.join(ROOT, "plugins", "filter"),
    FILES,
    HERE,
]

import containers_page  # noqa: E402
import ops_model  # noqa: E402
import portal_access  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import test_portal_ops_151 as ops151  # noqa: E402
import test_no_side_scroll as nss  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402

ADMIN_CN = "OPS.ADMIN.A.1000000001"
VIEWER_CN = "OPS.VIEWER.C.1000000003"
SM_ONLY_CN = "OPS.SMONLY.D.1000000004"
NO_INSIGHTS_CN = "OPS.NOINS.E.1000000005"
SNAP_TPL_CN = "OPS.SNAPTPL.F.1000000006"

ALL_OPS_PAGES = (
    ("ops", "/ops", "VI & NetApp"),
    ("snapmirror", "/ops/snapmirror", "SnapMirror"),
    ("snapshots", "/ops/snapshots", "NetApp snapshots"),
    ("containers", "/containers", "Containers"),
    ("insights", "/insights", "Ticket insights"),
    ("ad", "/ad", "Active Directory"),
    ("sitemap", "/sitemap", "Site map"),
)


def _make_snap_doc():
    return {
        "read_at": "2026-12-10T09:00:00Z",
        "run_id": 1,
        "rows": [
            {
                "cluster": "ntap-sitea-01",
                "volume_uuid": "vol-uuid-1",
                "volume": "vol_sitea_data",
                "svm": "svm_sitea",
                "uuid": "snap-uuid-1",
                "name": "weekly-2026-10-01",
                "created": "2026-10-01T09:00:00Z",
                "age_days": 70,
                "eligible": True,
                "protected_reason": "",
                "size_bytes": 1024 * 1024,
                "size_source": "cli",
            },
        ],
        "min_age_days": 30,
        "max_picks": 25,
        "reads": [{"cluster": "SITEA", "address": "ntap-sitea-01", "error": "", "count": 1}],
        "allowed": [],
    }


def _make_containers_doc():
    return {
        "read_at": "2026-12-10T09:00:00Z",
        "job": 42,
        "settings": {"interval": 5, "images": 50, "volumes": 25},
        "hosts": [
            {
                "name": "app01.corp.example.mil",
                "owners": [{"owner": "root", "errors": []}],
                "containers": [
                    {
                        "id": "a" * 64,
                        "name": "portal-web",
                        "image": "registry.corp.example.mil/site/web:1",
                        "owner": "root",
                        "state": "running",
                        "health": "healthy",
                        "started": "2026-12-09T09:00:00Z",
                        "cpu": "5%",
                        "memory": "120 MiB / 1 GiB",
                        "restarts": 0,
                        "ports": {},
                        "mounts": [],
                        "labels": {},
                    }
                ],
                "images": [],
                "volumes": [],
                "health": "healthy",
                "cpu": "5.0%",
                "memory": "0.12 GiB",
                "memory_bytes": 16 * 1024 ** 3,
                "read_at": "2026-12-10T09:00:00Z",
                "image_bytes": 1024 ** 3,
                "volume_bytes": 512 * 1024 ** 2,
                "partial": False,
                "partial_reason": "",
            }
        ],
    }


def _make_insights_doc():
    return {
        "scope": "all",
        "hops": 3,
        "risk": False,
        "org": [["all", "All sites", "", 2], ["s1", "SITEA", "all", 2]],
        "periods": [{"name": "30d", "label": "Last 30 days"}],
        "period": {"name": "30d", "label": "Last 30 days", "title": "Last 30 days"},
        "states": ["1", "2", "6"],
        "categories": ["Infrastructure"],
        "holds": ["Awaiting Vendor"],
        "full": {"read": "2026-12-10 08:00 CET", "stale": False, "age": 1, "zone": "Europe/Berlin"},
        "queue": {"read": "2026-12-10 08:00 CET", "stale": False, "age": 1, "zone": "Europe/Berlin"},
        "figures": {
            "opened": 0, "completed": 0, "open": 0, "incidents": 0, "requests": 0,
            "resolved": 0, "repeat": None, "response": None, "resolution": None,
            "response_counts": [0, 0, 0], "resolution_counts": [0, 0, 0],
            "respond_h": None, "respond_h_p90": None, "resolve_h": None, "resolve_h_p90": None,
            "outcomes": {}, "changes": {},
        },
        "total": 0,
        "history": [],
        "trend": [],
    }


def _make_portal(test_case, wall_feedback=True, ad_on=True, insights_on=True, sitemap_on=True, readers=None, admins=None):
    tmp = tempfile.mkdtemp(prefix="ops-pgfb-", dir=os.environ.get("TMPDIR"))
    test_case.addCleanup(shutil.rmtree, tmp, True)
    act_path = os.path.join(tmp, "actions.json")
    with open(act_path, "w", encoding="utf-8") as fh:
        json.dump({"actions": {}}, fh)
    env = {
        "PORTAL_DATA": tmp,
        "PORTAL_REPORTS": tmp,
        "PORTAL_ACTIONS": act_path,
        "PORTAL_AAP_URL": "https://aap.corp.example.mil",
        "PORTAL_AAP_TOKEN": "tok",
        "PORTAL_PATH": "/portal/",
        "PORTAL_WALL": "1",
        "PORTAL_WALL_MONITOR_OPTS": {},
        "PORTAL_OPERATIONS": "1",
        "PORTAL_NETAPP": "1",
        "PORTAL_AD": "1" if ad_on else "0",
        "PORTAL_INSIGHTS": "1" if insights_on else "0",
        "PORTAL_SITE_MAP": "1" if sitemap_on else "0",
        "PORTAL_SITE_MAP_COORDS": {"SITEA": [50.1, 8.6], "SITEB": [48.1, 11.5]},
        "PORTAL_WALL_FEEDBACK": "1" if wall_feedback else "0",
        "PORTAL_ADMINS": json.dumps(admins if admins is not None else [ADMIN_CN]),
        "PORTAL_READERS": json.dumps(readers if readers is not None else [ADMIN_CN, VIEWER_CN, NO_INSIGHTS_CN]),
        "PORTAL_REPORT_DB": json.dumps({"host": "db.corp.example.mil", "database": "reports", "user": "ro", "password": "x"}),
    }
    cfg = sp.Config(env)
    portal = sp.Portal(cfg, aap=ops151._FakeAap(), log=sp.Log(""), cache_catalog=False, start_ad=False)
    portal.snapshot_inventory = lambda: _make_snap_doc()
    view = ops151._make_sample_view(now=time.time())

    class _Col:
        def view(self_inner):
            return view

    class _FleetReader:
        def viewed(self_inner):
            pass

        def snapshot(self_inner):
            now = time.time()
            return {"state": "ok", "at": now, "nodes": [
                {"NodeID": 11, "Caption": "esx-xa01-01.corp.example.mil", "Status": 1, "LastSync": sp.now_iso(now - 5)},
                {"NodeID": 21, "Caption": "esx-xb02-01.corp.example.mil", "Status": 1, "LastSync": sp.now_iso(now - 5)},
            ]}

    wall = sp.WallLive(cfg, portal.log, collector=_Col())
    wall.fleet = sp.wall_fleet.Board(cfg, portal.log, reader=_FleetReader())
    import insights_page
    with mock.patch.object(insights_page.Reader, "available", return_value=bool(insights_on)):
        handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), wall=wall)
    if insights_on:
        cfg.insights = True
    return tmp, cfg, portal, wall, handler


def _req(handler, portal, method, path, cn=VIEWER_CN, body=None, csrf=True, token=None):
    h = handler.__new__(handler)
    h.command = method
    h.path = path
    h.request_version = "HTTP/1.1"
    h.requestline = "%s %s HTTP/1.1" % (method, path)
    h.client_address = ("192.0.2.9", 4321)
    hdrs = {"Host": "portal.corp.example.mil"}
    if cn:
        hdrs["X-SSL-Client-Verify"] = "SUCCESS"
        hdrs["X-SSL-Client-S-DN"] = "CN=%s,O=Example,C=US" % cn
    raw = b""
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
        hdrs["Content-Length"] = str(len(raw))
    if method == "POST" and csrf and cn:
        hdrs["Origin"] = "https://portal.corp.example.mil"
        hdrs["X-Forwarded-Proto"] = "https"
        hdrs["X-Portal-Token"] = portal.token(cn) if token is None else token
    h.headers = hdrs
    h.rfile = io.BytesIO(raw)
    h.wfile = io.BytesIO()
    if method == "GET":
        h.do_GET()
    else:
        h.do_POST()
    head, resp_body = h.wfile.getvalue().split(b"\r\n\r\n", 1)
    code = int(head.decode("utf-8").split("\r\n", 1)[0].split()[1])
    return code, resp_body.decode("utf-8")


class OpsPageFeedbackHtmlTests(unittest.TestCase):
    def test_disabled_page_has_no_feedback_hook(self):
        _, cfg, _, _, _ = _make_portal(self, ad_on=False)
        self.assertEqual(sp.ops_feedback_attrs(cfg, VIEWER_CN, "ad"), "")

    def test_containers_feedback_in_inventory_card(self):
        with open(os.path.join(FILES, "static", "containers.js")) as f:
            js = f.read()
        note = js.split("function inventoryNote(", 1)[1].split("async function refresh(", 1)[0]
        self.assertIn('root.classList.add("b-empty")', note)
        self.assertIn('window.SAOpsFeedback.mount(feedback, root,', note)
        self.assertIn('head.append(heading, feedback)', note)
        self.assertIn('card.append(head, msg,', note)
        # A refresh with the card already there changes its text only (an open Feedback form is not thrown away).
        self.assertLess(note.index('if (shown) { shown.textContent = text; return; }'), note.index('createElement("section")'))
        with open(os.path.join(FILES, "static", "site-bar.css")) as f:
            self.assertIn("#containers.b-empty>:not(.b-inventory){display:none", f.read())

    def test_every_ops_page_has_hook_once_and_none_when_off(self):
        _, cfg, portal, _, handler = _make_portal(self, wall_feedback=True)
        grant_pages(cfg, [k for k, _, _ in ALL_OPS_PAGES], [VIEWER_CN])
        for key, path, label in ALL_OPS_PAGES:
            code, html = _req(handler, portal, "GET", path, cn=VIEWER_CN)
            self.assertEqual(code, 200, (key, path, html[:200]))
            self.assertEqual(html.count('data-ops-feedback="%s"' % key), 1, key)
            self.assertIn('data-ops-feedback-title="%s"' % label.replace("&", "&amp;"), html, key)
            self.assertNotIn("data-ops-feedback-list=", html, key)
            self.assertNotRegex(html, r"<style|\sstyle=|\son[a-z]+=|<script(?![^>]*\ssrc=)", key)

            code_a, html_a = _req(handler, portal, "GET", path, cn=ADMIN_CN)
            self.assertEqual(code_a, 200, key)
            self.assertEqual(html_a.count('data-ops-feedback="%s"' % key), 1, key)
            self.assertIn('data-ops-feedback-list="/portal/ops/feedback"', html_a, key)

        # Feedback off -> no page carries the hook
        _, cfg_off, portal_off, _, handler_off = _make_portal(self, wall_feedback=False)
        grant_pages(cfg_off, [k for k, _, _ in ALL_OPS_PAGES], [VIEWER_CN])
        for key, path, _ in ALL_OPS_PAGES:
            code, html = _req(handler_off, portal_off, "GET", path, cn=VIEWER_CN)
            self.assertEqual(code, 200, key)
            self.assertNotIn("data-ops-feedback=", html, key)


class OpsPageFeedbackApiAndAdminTests(unittest.TestCase):
    def test_post_all_pages_admin_list_and_csv(self):
        _, cfg, portal, _, handler = _make_portal(self, wall_feedback=True)
        grant_pages(cfg, [k for k, _, _ in ALL_OPS_PAGES], [VIEWER_CN])

        for key, _, label in ALL_OPS_PAGES:
            code, raw = _req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN, body={
                "item_id": key,
                "item_type": "page",
                "item_title": "Spoofed title",
                "rating": "wrong",
                "comment": "Note for %s" % key,
                "layout": "tabbed",
            })
            self.assertEqual(code, 201, (key, raw))
            entry = json.loads(raw)["entry"]
            self.assertEqual(entry["item_type"], "page")
            self.assertEqual(entry["item_id"], key)
            self.assertEqual(entry["item_title"], label)

        # Viewer cannot read admin feedback list/API/CSV
        for p in ("/ops/feedback", "/ops/feedback.csv", "/api/ops/feedback"):
            c, _ = _req(handler, portal, "GET", p, cn=VIEWER_CN)
            self.assertEqual(c, 403, p)

        # Admin sees Page filter option and all 7 page names in HTML, JSON, and CSV
        c_h, html = _req(handler, portal, "GET", "/ops/feedback?type=page", cn=ADMIN_CN)
        self.assertEqual(c_h, 200)
        self.assertIn('<option value="page" selected>Page</option>', html)
        for _, _, label in ALL_OPS_PAGES:
            self.assertIn(sp.esc(label), html)

        c_j, jtxt = _req(handler, portal, "GET", "/api/ops/feedback?type=page", cn=ADMIN_CN)
        self.assertEqual(c_j, 200)
        rows = json.loads(jtxt)["rows"]
        self.assertEqual({r["item_id"] for r in rows}, {k for k, _, _ in ALL_OPS_PAGES})
        self.assertEqual({r["item_title"] for r in rows}, {lbl for _, _, lbl in ALL_OPS_PAGES})

        c_c, ctxt = _req(handler, portal, "GET", "/ops/feedback.csv?type=page", cn=ADMIN_CN)
        self.assertEqual(c_c, 200)
        parsed = list(csv.DictReader(io.StringIO(ctxt)))
        self.assertEqual(len(parsed), len(ALL_OPS_PAGES))
        self.assertEqual({r["type"] for r in parsed}, {"page"})
        self.assertEqual({r["item"] for r in parsed}, {lbl for _, _, lbl in ALL_OPS_PAGES})

    def test_narrow_access_refusals_and_existing_alert_feedback(self):
        _, cfg, portal, _, handler = _make_portal(self, wall_feedback=True, readers=[ADMIN_CN, VIEWER_CN, NO_INSIGHTS_CN])
        # Explicit grants: VIEWER has all 7; SM_ONLY has ONLY snapmirror (outside readers);
        # NO_INSIGHTS has ops+snapmirror+snapshots+containers+ad+sitemap, NOT insights.
        grant_pages(cfg, [k for k, _, _ in ALL_OPS_PAGES], [VIEWER_CN])
        # Make ops, insights, and ad restricted so exclusions apply
        doc, err = cfg.access.read(for_write=True)
        rev = cfg.access.revision(doc, err)
        doc = copy.deepcopy(doc)
        doc["portal_page_access"]["snapmirror"] = {"mode": "locked", "View": {"person": [VIEWER_CN, SM_ONLY_CN], "group": []}}
        doc["portal_page_access"]["ops"] = {"mode": "locked", "View": {"person": [VIEWER_CN, NO_INSIGHTS_CN], "group": []}}
        doc["portal_page_access"]["insights"] = {"mode": "locked", "View": {"person": [VIEWER_CN], "group": []}}
        doc["portal_page_access"]["ad"] = {"mode": "locked", "View": {"person": [VIEWER_CN, SM_ONLY_CN], "group": []}}
        cfg.access.save(doc, rev, ADMIN_CN, "2026-01-01T00:00:00Z")
        cfg.grant_store.reload()
        orig_mtg = cfg.grant_store.matching_template_grants
        cfg.grant_store.matching_template_grants = lambda _cfg, cn, *a, **kw: (
            [{"subject": SM_ONLY_CN, "target_type": "person", "templates": [{"key": "page_snapmirror", "view": True}]}]
            if cn == SM_ONLY_CN else orig_mtg(_cfg, cn, *a, **kw)
        )
        self.addCleanup(setattr, cfg.grant_store, "matching_template_grants", orig_mtg)

        # SM_ONLY can post page feedback for snapmirror, refused for ops, ad, and alert feedback
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SM_ONLY_CN,
                              body={"item_id": "snapmirror", "item_type": "page", "rating": "useful"})[0], 201)
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SM_ONLY_CN,
                              body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 403)
        # An access row alone cannot extend the page grant that admitted SM_ONLY.
        self.assertFalse(portal.may_use(SM_ONLY_CN))
        self.assertTrue(cfg.page_allowed(SM_ONLY_CN, "ad"))
        self.assertEqual(_req(handler, portal, "GET", "/ad", cn=SM_ONLY_CN)[0], 403)
        ad = {"item_id": "ad", "item_type": "page", "rating": "useful"}
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SM_ONLY_CN, body=ad)[0], 403)
        _, raw = _req(handler, portal, "GET", "/api/ops/feedback?type=page", cn=ADMIN_CN)
        self.assertEqual([r["item_id"] for r in json.loads(raw)["rows"]], ["snapmirror"])
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN, body=ad)[0], 201)
        alert = {"item_id": "alert-1", "item_type": "alert", "rating": "noisy"}
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SM_ONLY_CN, body=alert)[0], 403)
        # The same for the VI & NetApp page: an access row for it does not open its problem feedback either.
        doc, err = cfg.access.read(for_write=True)
        rev = cfg.access.revision(doc, err)
        doc = copy.deepcopy(doc)
        doc["portal_page_access"]["ops"]["View"]["person"].append(SM_ONLY_CN)
        cfg.access.save(doc, rev, ADMIN_CN, "2026-01-01T00:00:01Z")
        cfg.grant_store.reload()
        self.assertTrue(cfg.page_allowed(SM_ONLY_CN, "ops"))
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SM_ONLY_CN, body=alert)[0], 403)
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SM_ONLY_CN,
                              body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 403)
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=NO_INSIGHTS_CN, body=alert)[0], 201)

        # NO_INSIGHTS has ops, not insights
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=NO_INSIGHTS_CN,
                              body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 201)
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=NO_INSIGHTS_CN,
                              body={"item_id": "insights", "item_type": "page", "rating": "useful"})[0], 403)

        # Template-only snapshots viewer (when snapshots page is not restricted) can post page:snapshots, not page:ops
        doc2, err2 = cfg.access.read(for_write=True)
        rev2 = cfg.access.revision(doc2, err2)
        doc2 = copy.deepcopy(doc2)
        doc2["portal_page_access"]["snapshots"] = {"mode": "open"}
        cfg.access.save(doc2, rev2, ADMIN_CN, "2026-01-01T00:00:00Z")
        orig_snap_tpl = portal.snapshots_by_template
        orig_may_use = portal.may_use
        portal.snapshots_by_template = lambda cn, blocks=True: cn == SNAP_TPL_CN
        portal.may_use = lambda cn: True if cn == SNAP_TPL_CN else orig_may_use(cn)
        try:
            self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SNAP_TPL_CN,
                                  body={"item_id": "snapshots", "item_type": "page", "rating": "useful"})[0], 201)
            self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=SNAP_TPL_CN,
                                  body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 403)
        finally:
            portal.snapshots_by_template = orig_snap_tpl
            portal.may_use = orig_may_use

        # Unknown page keys refused with 400
        for bad in ("bogus", "zta", "demands", "wall", ""):
            c, raw = _req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN,
                          body={"item_id": bad, "item_type": "page", "rating": "useful"})
            self.assertEqual(c, 400, (bad, raw))

        # Missing/wrong CSRF token refused with 403
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN, csrf=False,
                              body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 403)
        self.assertEqual(_req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN, token="wrong-token",
                              body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 403)

        # 501-character comment refused with 400
        c_long, raw_long = _req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN,
                                body={"item_id": "ops", "item_type": "page", "rating": "wrong", "comment": "x" * 501})
        self.assertEqual(c_long, 400, raw_long)
        self.assertIn("500", raw_long)

        # Old per-problem VI & NetApp feedback still works
        c_alert, raw_alert = _req(handler, portal, "POST", "/api/ops/feedback", cn=VIEWER_CN, body={
            "item_id": "al-host-down-1",
            "item_type": "alert",
            "item_title": "esx-xa01-04 down",
            "rating": "noisy",
            "comment": "Known maintenance",
            "layout": "overview",
        })
        self.assertEqual(c_alert, 201, raw_alert)
        self.assertEqual(json.loads(raw_alert)["entry"]["item_type"], "alert")

        # Disabled page -> 404
        _, cfg_dis, portal_dis, _, handler_dis = _make_portal(self, wall_feedback=True, ad_on=False)
        grant_pages(cfg_dis, ["ops"], [VIEWER_CN])
        self.assertEqual(_req(handler_dis, portal_dis, "POST", "/api/ops/feedback", cn=VIEWER_CN,
                              body={"item_id": "ad", "item_type": "page", "rating": "useful"})[0], 404)

        # Feedback off -> 404
        _, cfg_off, portal_off, _, handler_off = _make_portal(self, wall_feedback=False)
        grant_pages(cfg_off, ["ops"], [VIEWER_CN])
        self.assertEqual(_req(handler_off, portal_off, "POST", "/api/ops/feedback", cn=VIEWER_CN,
                              body={"item_id": "ops", "item_type": "page", "rating": "useful"})[0], 404)


class OpsPageFeedbackBrowserTests(unittest.TestCase):
    def _start_server(self, wall_feedback=True):
        tmp, cfg, portal, wall, real_handler = _make_portal(self, wall_feedback=wall_feedback)
        grant_pages(cfg, [k for k, _, _ in ALL_OPS_PAGES], [VIEWER_CN])
        ad_fx = rf.load_fixture(rf.FIXTURE_DIR).get("ad", {})
        ad_db = nss._seed_ad_sqlite(ad_fx)
        self.addCleanup(ad_db.db.close)

        class _TestHandler(real_handler):
            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _TestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        portal_port = srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _proxy(self, method):
                ln = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(ln) if ln else None
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=%s,O=Example,C=US" % VIEWER_CN,
                    "Host": "127.0.0.1:%d" % front.server_address[1],
                }
                if method == "POST":
                    hdrs["Origin"] = "https://127.0.0.1:%d" % front.server_address[1]
                    hdrs["X-Forwarded-Proto"] = "https"
                    for k in ("Content-Type", "X-Portal-Token"):
                        if self.headers.get(k):
                            hdrs[k] = self.headers[k]
                fwd_path = self.path[7:] if self.path.startswith("/portal/") else ("/" if self.path == "/portal" else self.path)
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (portal_port, fwd_path),
                                             data=body, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=15) as r:
                        st, raw, hd = r.status, r.read(), r.headers
                except urllib.error.HTTPError as e:
                    st, raw, hd = e.code, e.read(), e.headers
                self.send_response(st)
                for k in ("Content-Type", "Cache-Control", "Location"):
                    if hd.get(k):
                        self.send_header(k, hd[k])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._proxy("GET")

            def do_POST(self):
                self._proxy("POST")

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        return tmp, "http://127.0.0.1:%d" % front.server_address[1], ad_db

    def test_all_ops_pages_feedback_button_1280_and_800(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")

        c_patch = mock.patch.object(containers_page, "read", return_value=_make_containers_doc())
        import insights_page
        i_patch = mock.patch.object(insights_page.Reader, "read", return_value=_make_insights_doc())
        tmp, base, ad_db = self._start_server(wall_feedback=True)
        ad_patch = mock.patch.object(sp.AdDb, "_connect", new=lambda _self: ad_db)

        page_specs = [
            ("ops", "/portal/ops?freeze=1#overview", "VI & NetApp", "!!document.querySelector('#vi-netapp .gl-head .ops-fb-btn')"),
            ("snapmirror", "/portal/ops/snapmirror", "SnapMirror", "!!document.querySelector('#snapmirror .sm-hd .ops-fb-btn')"),
            ("snapshots", "/portal/ops/snapshots", "NetApp snapshots", "!!document.querySelector('#snapshots .sn-heading .ops-fb-btn')"),
            ("containers", "/portal/containers", "Containers", "!!document.querySelector('#containers > header .ops-fb-btn')"),
            ("insights", "/portal/insights", "Ticket insights", "!!document.querySelector('#ins-app .ihead .ops-fb-btn, #ins-app .ops-fb-btn')"),
            ("ad", "/portal/ad", "Active Directory", "!!document.querySelector('.hero .ops-fb-btn')"),
            ("sitemap", "/portal/sitemap", "Site map", "!!document.querySelector('#site-map .sm-hud .ops-fb-btn')"),
        ]

        fb_file = os.path.join(tmp, "ops-feedback.jsonl")
        with c_patch, i_patch, ad_patch:
            cdp = rf.CdpClient(browser, width=1280, height=900)
            self.addCleanup(cdp.close)
            cdp.call("Runtime.enable")
            cdp.call("Log.enable")
            js_errors = []

            def on_msg(m):
                if m.get("method") == "Runtime.exceptionThrown":
                    js_errors.append(str(m.get("params", {}).get("exceptionDetails", {}).get("text", "exception")))

            orig_handle = getattr(cdp, "_on_event", None)
            if callable(orig_handle):
                cdp._on_event = lambda m: (on_msg(m), orig_handle(m))

            for key, path, label, ready_js in page_specs:
                for width in (1280, 800):
                    with self.subTest(page=key, width=width):
                        cdp.set_viewport(width, 900)
                        cdp.go(base + path)
                        self.assertTrue(cdp.wait_js(ready_js, timeout=15), "%s @ %d did not render button" % (key, width))
                        info = cdp.js("""(() => {
                          const btns = Array.from(document.querySelectorAll('.ops-fb-btn'));
                          const b = btns[0];
                          const r = b ? b.getBoundingClientRect() : null;
                          return {
                            count: btns.length,
                            text: b ? b.textContent.trim() : '',
                            rect: r ? {l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width, h: r.height} : null,
                            scrollW: document.documentElement.scrollWidth,
                            innerW: window.innerWidth
                          };
                        })()""")
                        self.assertEqual(info["count"], 1, (key, width, info))
                        self.assertIsNotNone(info["rect"])
                        self.assertGreater(info["rect"]["w"], 20, (key, width, info))
                        self.assertGreater(info["rect"]["h"], 16, (key, width, info))
                        self.assertLessEqual(info["rect"]["r"], info["innerW"] + 1, (key, width, info))
                        self.assertLessEqual(info["scrollW"], info["innerW"] + 1, (key, width, info))

                        # Open menu, verify prompt, close with Escape and confirm focus returns
                        cdp.js("document.querySelector('.ops-fb-btn').click()")
                        self.assertTrue(cdp.wait_js("(() => { const p = document.querySelector('.ops-fb-pop'); return p && !p.hidden && p.textContent.includes('Was this page'); })()", timeout=5))
                        pop_box = cdp.js("(() => { const r = document.querySelector('.ops-fb-pop').getBoundingClientRect(); return {l: r.left, r: r.right, innerW: window.innerWidth}; })()")
                        self.assertGreaterEqual(pop_box["l"], -1, (key, width, pop_box))
                        self.assertLessEqual(pop_box["r"], pop_box["innerW"] + 1, (key, width, pop_box))

                        cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                        cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                        self.assertTrue(cdp.wait_js("document.querySelector('.ops-fb-pop').hidden && document.activeElement === document.querySelector('.ops-fb-btn')", timeout=5))

                        # Submit Wrong + comment
                        note = "Check %s at %d" % (key, width)
                        cdp.js("document.querySelector('.ops-fb-btn').click()")
                        self.assertTrue(cdp.wait_js("!!document.querySelector('.ops-fb-item[data-rating=\"wrong\"]')", timeout=5))
                        cdp.js("document.querySelector('.ops-fb-item[data-rating=\"wrong\"]').click()")
                        self.assertTrue(cdp.wait_js("!!document.querySelector('.ops-fb-form:not([hidden]) .ops-fb-input')", timeout=5))
                        cdp.js("(() => { const i = document.querySelector('.ops-fb-input'); i.value = %s; document.querySelector('.ops-fb-send').click(); })()" % json.dumps(note))
                        self.assertTrue(cdp.wait_js("document.querySelector('.ops-fb-btn').textContent.includes('Feedback: wrong') && document.querySelector('.ops-fb-pop').hidden", timeout=8))
                        self.assertLessEqual(cdp.js("document.documentElement.scrollWidth"), width + 1, (key, width))

                        with open(fb_file, encoding="utf-8") as fh:
                            rows = [json.loads(ln) for ln in fh if ln.strip()]
                        self.assertTrue(
                            any(r.get("item_type") == "page" and r.get("item_id") == key
                                and r.get("item_title") == label and r.get("rating") == "wrong"
                                and r.get("comment") == note for r in rows),
                            (key, width, rows[-3:]),
                        )
            self.assertEqual(js_errors, [], js_errors)

        # Feedback off -> zero buttons rendered in browser
        _, base_off, _ = self._start_server(wall_feedback=False)
        cdp2 = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp2.close)
        cdp2.go(base_off + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp2.wait_js("!!document.querySelector('#vi-netapp .gl-head')", timeout=15))
        self.assertEqual(cdp2.js("document.querySelectorAll('.ops-fb-btn').length"), 0)


if __name__ == "__main__":
    unittest.main()
