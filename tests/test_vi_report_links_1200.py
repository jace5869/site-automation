#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.200.0 Piece B: Tests for VI & NetApp links to the Reports index areas.

Covers:
- Viewer with Reports right gets both "VMware reports" and "NetApp reports" links;
  viewer without Reports right gets neither.
- Links follow matching report names in the published HTML, including custom tabs.
- Real index built by site_report_web.index_html using roles/site_email/defaults/main.yml
  report_web_tabs resolves to exact area IDs; 1.199.0-shape indexes (no id="area-..."
  or data-area) resolve via heading/label fallback in both board and legacy themes.
- netapp_only=True offers only "NetApp reports".
- Unknown area in the address does nothing (no error, no scroll, no mark).
- Headless Chrome E2E at 1280 and 800 px (skips cleanly when Chrome is missing):
  clicking "VMware reports" / "NetApp reports" navigates through the real portal
  handler (_report()) to the report index with the target area visible, open,
  in view, and marked; folded <details> opens; reduced motion disables transition;
  no horizontal scroll on either page.
Placeholders only: SITEA, SITEB, corp.example.mil, 192.0.2.x, OPERATOR1, OPERATOR2.
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
STATIC = os.path.join(FILES, "static")
EMAIL_LIB = os.path.join(REPO, "roles", "site_email", "library")
UTILS = os.path.join(REPO, "plugins", "module_utils")
FILTERS = os.path.join(REPO, "plugins", "filter")
for p in (FILES, EMAIL_LIB, UTILS, FILTERS, os.path.join(REPO, "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

for _name in ("site_aap", "site_report_page", "site_banner", "site_time", "site_report_files", "site_festive", "site_portal_looks"):
    _spec = importlib.util.spec_from_file_location("ansible.module_utils." + _name, os.path.join(UTILS, _name + ".py"))
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules["ansible.module_utils." + _name] = _mod
    _spec.loader.exec_module(_mod)

import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import site_report_web as rw  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402

BROWSER = rf.find_browser()
VIEWER_CN = "OPERATOR1"
LIMITED_CN = "OPERATOR2"


def _load_tabs():
    with open(os.path.join(REPO, "roles", "site_email", "defaults", "main.yml"), encoding="utf-8") as fh:
        return yaml.safe_load(fh)["report_web_tabs"]


def _sample_reports(include_vmware=True, include_netapp=True, include_linux=True):
    out = []
    if include_vmware:
        out.append({
            "key": "vmware-host-health",
            "name": "VMware - host health",
            "title": "SITEA: 1 warning across 2 clusters",
            "status": "warning",
            "when": "2026-12-28 08:00 UTC",
            "job": "101",
            "page": "vmware-host-health/2026-12-28.html",
            "latest": "vmware-host-health/latest.html",
            "counts": {"critical": 0, "warning": 1, "low": 0},
            "runs": [{"page": "vmware-host-health/2026-12-28.html", "status": "warning",
                      "when": "2026-12-28 08:00 UTC", "job": "101", "title": "SITEA: 1 warning"}],
            "trend": [{"when": "2026-12-28 08:00 UTC", "status": "warning",
                       "counts": {"critical": 0, "warning": 1, "low": 0}}],
        })
    if include_netapp:
        out.append({
            "key": "netapp-ontap-health-report",
            "name": "NetApp - ONTAP health report",
            "title": "SITEA: all aggregates healthy",
            "status": "ok",
            "when": "2026-12-28 08:10 UTC",
            "job": "102",
            "page": "netapp-ontap-health-report/2026-12-28.html",
            "latest": "netapp-ontap-health-report/latest.html",
            "counts": {"critical": 0, "warning": 0, "low": 0},
            "runs": [{"page": "netapp-ontap-health-report/2026-12-28.html", "status": "ok",
                      "when": "2026-12-28 08:10 UTC", "job": "102", "title": "SITEA: all aggregates healthy"}],
            "trend": [{"when": "2026-12-28 08:10 UTC", "status": "ok",
                       "counts": {"critical": 0, "warning": 0, "low": 0}}],
        })
    if include_linux:
        out.append({
            "key": "linux-health-check",
            "name": "Linux - health check",
            "title": "SITEA: all 4 servers OK",
            "status": "ok",
            "when": "2026-12-28 07:50 UTC",
            "job": "100",
            "page": "linux-health-check/2026-12-28.html",
            "latest": "linux-health-check/latest.html",
            "counts": {"critical": 0, "warning": 0, "low": 0},
            "runs": [{"page": "linux-health-check/2026-12-28.html", "status": "ok",
                      "when": "2026-12-28 07:50 UTC", "job": "100", "title": "SITEA: all 4 servers OK"}],
            "trend": [{"when": "2026-12-28 07:50 UTC", "status": "ok",
                       "counts": {"critical": 0, "warning": 0, "low": 0}}],
        })
    return out


def _write_reports(root, reports, tabs=None, theme="atlas", legacy_1199=False, write_json=True):
    os.makedirs(root, exist_ok=True)
    if write_json:
        with open(os.path.join(root, "index.json"), "w", encoding="utf-8") as fh:
            json.dump({"generated": "2026-12-28 09:00 UTC", "reports": reports, "banner": {}}, fh)
    html_text = rw.index_html(
        reports, "index.html", "SITEA reports", None, "2026-12-28 09:00 UTC",
        tabs if tabs is not None else _load_tabs(), theme, "", None, "", "", "/portal/",
    )
    if legacy_1199:
        # Match 1.199.0 index shape: no id="area-..." and no data-area="..." attributes on section.area.
        html_text = re.sub(r' id="area-[^"]*"', "", html_text)
        html_text = re.sub(r' data-area="[^"]*"', "", html_text)
    with open(os.path.join(root, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(html_text)
    with open(os.path.join(root, rw.INDEX_SCRIPT_FILE), "w", encoding="utf-8") as fh:
        fh.write(rw.INDEX_SCRIPT)
    for r in reports:
        for rel in (r.get("latest"), r.get("page")):
            if not rel:
                continue
            p = os.path.join(root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("<!doctype html><html><head><title>%s</title></head><body><h1>%s</h1></body></html>"
                         % (r["name"], r["name"]))
    return html_text


def _extract_links_attr(page_html):
    m = re.search(r'data-report-links="([^"]*)"', page_html)
    if not m:
        return []
    import html as htmllib
    return json.loads(htmllib.unescape(m.group(1)))


def _make_cfg(tmp, reports_dir, viewers=(), extra_env=None):
    act_path = os.path.join(tmp, "actions.json")
    if not os.path.exists(act_path):
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
    data_dir = os.path.join(tmp, "data")
    os.makedirs(data_dir, exist_ok=True)
    env = {
        "PORTAL_DATA": data_dir,
        "PORTAL_REPORTS": reports_dir,
        "PORTAL_ACTIONS": act_path,
        "PORTAL_PATH": "/portal/",
        "PORTAL_READERS": json.dumps(list(viewers)),
        "PORTAL_OPERATIONS": "true",
        "PORTAL_NETAPP": "true",
        "PORTAL_WALL": "false",
        "PORTAL_WALL_ENCLAVE": "SITEA-UNCLASS",
        "PORTAL_LOOK": "metro-atlas",
        "PORTAL_ASK_ACT": "false",
        "PORTAL_INSIGHTS": "false",
        "PORTAL_ZTA": "false",
        "PORTAL_DEMANDS": "false",
        "PORTAL_AD": "false",
        "PORTAL_SITE_MAP": "false",
        "PORTAL_TIME_ZONE": "Europe/Berlin",
    }
    if extra_env:
        env.update(extra_env)
    return sp.Config(env)


def _bind_server(handler_cls, start=19991, end=20040):
    last = None
    for port in range(start, end + 1):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
        except OSError as exc:
            last = exc
    raise RuntimeError("No free port in %d..%d: %s" % (start, end, last))


class _FakeAap:
    ids = {}
    listing = {}
    ok = True
    error = ""

    def host_search(self, *_a, **_kw):
        return []


class _FakePortal:
    def __init__(self, cfg):
        self.cfg = cfg
        self.aap = _FakeAap()
        self.actions = {}
        self.GROUPS = ()
        self.log = type("_Log", (), {"add": lambda *_a, **_kw: None, "read": lambda *_a, **_kw: []})()

    def token(self, _cn, _bucket=None):
        return "tok-test-1200"

    def token_ok(self, _cn, _tok):
        return True

    def refresh_soon(self):
        pass

    def can_run_ops(self, _cn):
        return False

    def fix_scope(self, _cn):
        return ()

    def may_use(self, cn):
        return bool(cn)

    def log_reader_refusal(self, *_a, **_kw):
        pass

    def poll_ok(self, _cn):
        return True

    def summary(self, _cn):
        return {"running": 0, "recent": [], "approvals": 0}


class ViReportLinksUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-virl-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.reports = os.path.join(self.tmp, "reports")

    def test_both_links_for_reports_viewer_and_none_without_right(self):
        tabs = _load_tabs()
        _write_reports(self.reports, _sample_reports(), tabs=tabs, theme="atlas")
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        statics = sp.static_versions(STATIC) if hasattr(sp, "static_versions") else {}

        # Viewer with Reports right (viewer_133=True)
        links = sp.vi_report_links(cfg, VIEWER_CN)
        self.assertEqual([x["key"] for x in links], ["vmware", "netapp"])
        self.assertEqual(links[0]["href"], "/portal/reports/#area=vmware")
        self.assertEqual(links[0]["area_name"], "VMware")
        self.assertEqual(links[1]["href"], "/portal/reports/#area=network-and-storage")
        self.assertEqual(links[1]["area_name"], "Network and storage")

        page_ok = sp.vi_netapp_page(cfg, VIEWER_CN, statics, "tok")
        self.assertEqual(_extract_links_attr(page_ok), links)

        # Viewer without Reports right (viewer_133=False)
        self.assertEqual(sp.vi_report_links(cfg, LIMITED_CN), [])
        page_no = sp.vi_netapp_page(cfg, LIMITED_CN, statics, "tok")
        self.assertNotIn("data-report-links=", page_no)

    def test_custom_areas_and_cached_html_only(self):
        tabs = [dict(tab="Virtual", match=["VMware*"]), dict(tab="Storage", match=["NetApp*"])]
        _write_reports(self.reports, _sample_reports(), tabs=tabs)
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        with patch("builtins.open", wraps=open) as opened, patch.object(sp.portal_access, "report_pages") as owners:
            links = sp.vi_report_links(cfg, VIEWER_CN)
            self.assertEqual([(x["area_name"], x["href"]) for x in links],
                             [("Virtual", "/portal/reports/#area=virtual"), ("Storage", "/portal/reports/#area=storage")])
            self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN, netapp_only=True), links[1:])
            owners.assert_not_called()
            opened.assert_called_once_with(os.path.join(self.reports, "index.html"), "rb")
        # A republished index takes effect even when index.json still lists both reports.
        _write_reports(self.reports, _sample_reports(include_vmware=False), tabs=tabs, write_json=False)
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), links[1:])
        _write_reports(self.reports, _sample_reports(include_netapp=False), tabs=tabs, write_json=False)
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), links[:1])

    def test_first_matching_block_and_no_label_fallback_with_sections(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        path = Path(self.reports, "index.html")
        path.parent.mkdir()
        page = ('<label for="t1">VMware<span>1</span></label><label for="t2">NetApp<span>2</span></label>'
                '<section class="area a1"><h2 id="h-a1">A &amp; B <span class="n">1</span></h2>'
                '<span class="rn">%s</span></section>'
                '<section class="area a2" data-area="later"><a class="rn">%s</a></section>')
        for name in ("VM host", "vMs list", "VMware", "esxi", "vCenter checks", "Net&#65;pp", "ontap"):
            with self.subTest(name=name):
                path.write_text(page % (name, name))
                links = sp.vi_report_links(cfg, VIEWER_CN)
                key = "netapp" if name in ("Net&#65;pp", "ontap") else "vmware"
                self.assertEqual([(x["key"], x["area"], x["area_name"]) for x in links], [(key, "a-b", "A & B")])
        path.write_text(page % ("VMtools", "Linux") + '<a class="rn">NetApp outside</a>')
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])

    def _extra(self, key, name):
        r = dict(_sample_reports(include_netapp=False, include_linux=False)[0])
        r.update(key=key, name=name, page=key + "/2026-12-28.html", latest=key + "/latest.html")
        r["runs"] = [dict(r["runs"][0], page=r["page"])]
        return r

    def test_default_tabs_certificate_reports_do_not_take_the_vmware_link(self):
        # The default tabs put "VMware - certificate report" on Certificates, the tab before VMware.
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        reports = _sample_reports() + [self._extra("vmware-certificate-report", "VMware - certificate report"),
                                       self._extra("vmware-trust-store-report", "VMware - trust store report")]
        page = _write_reports(self.reports, reports)
        self.assertLess(page.index('data-area="certificates"'), page.index('data-area="vmware"'))
        self.assertEqual([(x["key"], x["area"]) for x in sp.vi_report_links(cfg, VIEWER_CN)],
                         [("vmware", "vmware"), ("netapp", "network-and-storage")])

    def test_own_tabs_most_reports_wins_and_a_repeated_slug_is_not_linked(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        path = Path(self.reports, "index.html")
        path.parent.mkdir()
        area = '<section class="area a%d"><h2 id="h-a%d">%s <span class="n">1</span></h2>%s</section>'
        rn = lambda *names: "".join('<a class="rn">%s</a>' % n for n in names)
        path.write_text(area % (1, 1, "Certs", rn("VMware - certificate report"))
                        + area % (2, 2, "Virtual", rn("VM - health report", "VM - snapshot report", "ONTAP check"))
                        + area % (3, 3, "Storage", rn("NetApp - health", "NetApp - snapshots")))
        self.assertEqual([(x["key"], x["area"]) for x in sp.vi_report_links(cfg, VIEWER_CN)],
                         [("vmware", "virtual"), ("netapp", "storage")])
        # "A+B" and "A B" both become a-b; the page opens the first, so the second is never the target.
        path.write_text(area % (1, 1, "A+B", rn("Linux - health check"))
                        + area % (2, 2, "A B", rn("VM - health report", "NetApp - health")))
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])

    def test_same_size_same_time_replacement_is_read_again(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        path = Path(self.reports, "index.html")
        path.parent.mkdir()
        area = '<section class="area a1"><h2 id="h-a1">Area <span class="n">1</span></h2><a class="rn">%s</a></section>'
        path.write_text(area % "VMware one")
        st = os.stat(path)
        self.assertEqual([x["key"] for x in sp.vi_report_links(cfg, VIEWER_CN)], ["vmware"])
        other = Path(self.reports, "index.new")
        other.write_text(area % "NetApp one")
        self.assertEqual(os.stat(other).st_size, st.st_size)
        os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(other, path)
        self.assertEqual(os.stat(path).st_mtime_ns, st.st_mtime_ns)
        self.assertEqual([x["key"] for x in sp.vi_report_links(cfg, VIEWER_CN)], ["netapp"])

    def test_unavailable_html_never_uses_json(self):
        _write_reports(self.reports, _sample_reports())
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        path = Path(self.reports, "index.html")
        outside = path.rename(Path(self.tmp, "outside.html"))
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])
        path.symlink_to(outside)
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])
        path.unlink()
        path.write_bytes(outside.read_bytes().ljust(2 * 1024 * 1024 + 1))
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])
        path.write_bytes(outside.read_bytes())
        with patch("builtins.open", side_effect=PermissionError):
            self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])

    def test_targets_match_built_index_and_1199_fixtures(self):
        tabs = _load_tabs()
        reps = _sample_reports()
        # Built 1.200.0 index has stable id="area-..." and data-area="..."
        html_new = _write_reports(self.reports, reps, tabs=tabs, theme="atlas", legacy_1199=False)
        self.assertIn('id="area-vmware"', html_new)
        self.assertIn('data-area="vmware"', html_new)
        self.assertIn('id="area-network-and-storage"', html_new)
        self.assertIn('data-area="network-and-storage"', html_new)
        # Preserve existing test_report_web.py contracts
        self.assertRegex(html_new, r'<section class="area a\d+')
        self.assertRegex(html_new, r'<label for="t\d">VMware<span')

        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        for link in sp.vi_report_links(cfg, VIEWER_CN):
            slug = link["href"].split("#area=", 1)[1]
            self.assertIn('id="area-%s"' % slug, html_new)
            self.assertIn('data-area="%s"' % slug, html_new)

        # 1.199.0 board shape (HTML only, no index.json, no area ids/attrs)
        r1199 = os.path.join(self.tmp, "reports_1199_board")
        html_old = _write_reports(r1199, reps, tabs=tabs, theme="atlas", legacy_1199=True, write_json=False)
        self.assertNotIn('id="area-', html_old)
        self.assertNotIn('data-area="', html_old)
        cfg_old = _make_cfg(self.tmp, r1199, viewers=[VIEWER_CN])
        links_old = sp.vi_report_links(cfg_old, VIEWER_CN)
        self.assertEqual([x["area"] for x in links_old], ["vmware", "network-and-storage"])

        # 1.199.0 legacy portal theme shape with tabs=() ("NetApp - ..." -> "NetApp")
        r1199_p = os.path.join(self.tmp, "reports_1199_portal")
        html_leg = _write_reports(r1199_p, reps, tabs=(), theme="portal", legacy_1199=True, write_json=True)
        self.assertIn(">NetApp <span", html_leg)
        cfg_leg = _make_cfg(self.tmp, r1199_p, viewers=[VIEWER_CN])
        links_leg = sp.vi_report_links(cfg_leg, VIEWER_CN)
        self.assertEqual([x["area"] for x in links_leg], ["vmware", "netapp"])

    def test_old_index_links_the_tab_that_holds_the_report(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        page = _write_reports(self.reports, _sample_reports(), theme="portal")
        self.assertNotIn('<section class="area', page)
        self.assertEqual([x["area"] for x in sp.vi_report_links(cfg, VIEWER_CN)], ["vmware", "network-and-storage"])
        page = _write_reports(self.reports, _sample_reports(), tabs=(), theme="portal")
        self.assertEqual([x["area"] for x in sp.vi_report_links(cfg, VIEWER_CN)], ["vmware", "netapp"])

    def test_old_index_tab_without_a_matching_report_is_not_linked(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        ucs = dict(_sample_reports(include_vmware=False, include_netapp=False)[0], key="cisco-ucs-health", name="Cisco UCS - health",
                   page="cisco-ucs-health/2026-12-28.html", latest="cisco-ucs-health/latest.html")
        ucs["runs"] = [dict(ucs["runs"][0], page=ucs["page"])]
        page = _write_reports(self.reports, [ucs], theme="portal")
        self.assertNotIn('<section class="area', page)
        self.assertIn(">Network and storage <span", page)
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])
        # a label alone (no row under it) is no link either
        Path(self.reports, "index.html").write_text(page + '<label for="t9">VMware</label><label for="t8">NetApp</label>')
        self.assertEqual(sp.vi_report_links(cfg, VIEWER_CN), [])

    def test_old_index_takes_the_tab_by_its_rows_not_by_its_name(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        ucs = dict(_sample_reports(include_vmware=False, include_netapp=False)[0], key="cisco-ucs-health", name="Cisco UCS - health",
                   page="cisco-ucs-health/2026-12-28.html", latest="cisco-ucs-health/latest.html")
        ucs["runs"] = [dict(ucs["runs"][0], page=ucs["page"])]
        reps = _sample_reports(include_linux=False) + [ucs]
        # decoy: "Network and storage" holds only the UCS report; the NetApp report sits on a tab of its own
        tabs = [dict(tab="Network and storage", match=["Cisco*"]), dict(tab="Filers", match=["NetApp*"]),
                dict(tab="Virtual", match=["VMware*"])]
        page = _write_reports(self.reports, reps, tabs=tabs, theme="portal")
        self.assertNotIn('<section class="area', page)
        self.assertIn(">Network and storage <span", page)
        self.assertEqual([(x["area"], x["area_name"]) for x in sp.vi_report_links(cfg, VIEWER_CN)],
                         [("virtual", "Virtual"), ("filers", "Filers")])

    def test_old_index_links_a_product_on_another_tab(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        cert = dict(_sample_reports(include_netapp=False, include_linux=False)[0], key="vmware-certificate-report",
                    name="VMware - certificate report", page="vmware-certificate-report/2026-12-28.html",
                    latest="vmware-certificate-report/latest.html")
        cert["runs"] = [dict(cert["runs"][0], page=cert["page"])]
        page = _write_reports(self.reports, [cert], theme="portal")      # default tabs: this report is on Certificates
        self.assertNotIn('<section class="area', page)
        self.assertEqual([(x["area"], x["area_name"]) for x in sp.vi_report_links(cfg, VIEWER_CN)],
                         [("certificates", "Certificates")])

    def test_old_index_row_without_a_page_still_counts(self):
        cfg = _make_cfg(self.tmp, self.reports, viewers=[VIEWER_CN])
        rep = dict(_sample_reports(include_vmware=False, include_linux=False)[0], latest="", page="", runs=[])
        page = _write_reports(self.reports, [rep], theme="portal")
        self.assertNotIn('<section class="area', page)
        self.assertEqual([x["area"] for x in sp.vi_report_links(cfg, VIEWER_CN)], ["network-and-storage"])


@unittest.skipUnless(BROWSER, "no google-chrome or chromium")
class ViReportLinksBrowserTests(unittest.TestCase):
    def _start_server(self, reports_dir, viewers, current_cn_box):
        tmp = tempfile.mkdtemp(prefix="sa-virl-e2e-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = _make_cfg(tmp, reports_dir, viewers=viewers)
        portal = _FakePortal(cfg)
        cfg.access = sp.portal_access.Store(cfg.data, portal.log, lambda *_a: None)
        grant_pages(cfg, ["ops"], [VIEWER_CN, LIMITED_CN])
        real_handler = sp.make_handler(cfg, portal, STATIC)

        class TestHandler(real_handler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                cn = current_cn_box[0]
                if self.path.startswith("/portal/api/ops"):
                    doc = {
                        "model_version": 1,
                        "now": time.time(),
                        "as_of": "2026-12-28 09:00 CET",
                        "zone": "Europe/Berlin",
                        "enclave": "SITEA-UNCLASS",
                        "unmanage_flag_hours": 8.0,
                        "has_no_site": False,
                        "centers": [{"code": "SITEA", "place": "Main campus", "vcenter": "sitea-vc01.corp.example.mil", "netapp": "na-sitea-01"}],
                        "summary": {"hosts_total": 2, "hosts_online": 2, "hosts_down": 0, "hosts_maint": 0,
                                    "clusters": 1, "datastores": 1, "aggregates": 1, "volumes": 1,
                                    "orphaned_vms": 0, "host_alarms": 0, "hosts_unmanaged": 0},
                        "counts": {"p1": 0, "p2": 0, "p3": 0, "alerts": 0},
                        "alerts": {"items": [], "p1": [], "p2": [], "p3": []},
                        "verdict": {"sev": "ok", "text": "All systems OK.", "sub": "all 2 feeds read, oldest 1m ago"},
                        "read": {"ok": 2, "total": 2, "not_read": [], "oldest_text": "1m ago", "as_of": "2026-12-28 09:00 CET"},
                        "center_health": [{
                            "code": "SITEA", "place": "Main campus", "p1": 0, "p2": 0, "p3": 0,
                            "vmware": {"name": "sitea-vc01", "read": True, "age_text": "1m ago", "state": "ok",
                                       "hosts_total": 2, "hosts_up": 2, "hosts_down": 0, "hosts_maint": 0,
                                       "n1_short": [], "problems": []},
                            "netapp": {"name": "na-sitea-01", "read": True, "age_text": "1m ago", "state": "ok",
                                       "sm_total": 0, "sm_ok": 0, "problems": []},
                        }],
                        "causes": [],
                        "vmware": {"clusters": [], "ds_warn": 80, "ds_crit": 90, "limits": {"cpu": [80, 90], "mem": [80, 90]}},
                        "vcenters": [{"name": "sitea-vc01.corp.example.mil", "short": "sitea-vc01", "site": "SITEA", "age_text": "1m ago"}],
                        "datastores": [],
                        "netapp": {"configured": True, "aggregates": [], "volumes": [], "nodes": [], "snapmirror": [],
                                   "disks": {"rows": [], "min_spares": 2}},
                        "me": {
                            "links": [],
                            "report_links": sp.vi_report_links(cfg, cn),
                            "user": cn,
                            "can_run": False,
                            "can_hide": False,
                            "can_pin": False,
                            "can_sources": False,
                            "sources_enabled": False,
                            "access_contact": "SITEA admin",
                            "actions_enabled": False,
                            "is_admin": False,
                            "can_feedback": False,
                        },
                    }
                    payload = json.dumps(doc).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.headers["X-SSL-Client-Verify"] = "SUCCESS"
                self.headers["X-SSL-Client-S-DN"] = "CN=" + cn
                if self.path == "/portal":
                    self.path = "/"
                elif self.path.startswith("/portal/"):
                    self.path = self.path[len("/portal"):]
                return super().do_GET()

        srv = _bind_server(TestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % srv.server_address[1]

    def _wait_for(self, cdp, expr, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if cdp.js(expr):
                return True
            time.sleep(0.1)
        return False

    def _set_viewport(self, cdp, w, h=900):
        cdp.set_viewport(w, h)
        time.sleep(0.15)

    def _overflow(self, cdp):
        return cdp.js("""(() => {
          const de = document.documentElement;
          const bad = [];
          for (const el of document.querySelectorAll('.gl-head, .gl-report-links, .gl-gauges, .gl-gauge-grp, .gl-gauge-head, main, .grid, .area')) {
            const st = getComputedStyle(el);
            if (el.hidden || st.display === 'none' || el.offsetParent === null) continue;
            if (el.scrollWidth > el.clientWidth + 2) bad.push(el.className + ':' + el.scrollWidth + '>' + el.clientWidth);
          }
          return {doc: de.scrollWidth - de.clientWidth, bad};
        })()""")

    def test_click_flow_1280_and_800(self):
        tmp = tempfile.mkdtemp(prefix="sa-virl-fx-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        reports_dir = os.path.join(tmp, "reports")
        _write_reports(reports_dir, _sample_reports(), tabs=_load_tabs(), theme="atlas", legacy_1199=False)
        cn_box = [VIEWER_CN]
        base = self._start_server(reports_dir, [VIEWER_CN], cn_box)

        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        for vw in (1280, 800):
            self._set_viewport(cdp, vw, 900)
            cdp.console_errors.clear()
            cdp.call("Page.navigate", url=base + "/portal/ops")
            self.assertTrue(self._wait_for(cdp, "document.querySelectorAll('.gl-report-links a.gl-report-link').length === 2 && document.querySelectorAll('.gl-gauge-head a.gl-report-link').length === 2"))
            # Check gauge head links + cue + no horizontal scroll on VI & NetApp
            info = cdp.js("""(() => {
              const headLinks = Array.from(document.querySelectorAll('.gl-report-links a.gl-report-link')).map(a => ({
                text: a.querySelector('span')?.textContent,
                href: a.getAttribute('href'),
                cue: a.querySelector('.gl-ext')?.textContent
              }));
              const gaugeLinks = Array.from(document.querySelectorAll('.gl-gauge-head a.gl-report-link')).map(a => a.querySelector('span')?.textContent);
              return {headLinks, gaugeLinks};
            })()""")
            self.assertEqual([x["text"] for x in info["headLinks"]], ["VMware reports", "NetApp reports"])
            self.assertEqual(info["headLinks"][0]["href"], "/portal/reports/#area=vmware")
            self.assertEqual(info["headLinks"][1]["href"], "/portal/reports/#area=network-and-storage")
            self.assertTrue(all(x["cue"] == "\u2197" for x in info["headLinks"]))
            self.assertEqual(info["gaugeLinks"], ["VMware reports", "NetApp reports"])
            ov = self._overflow(cdp)
            self.assertLessEqual(ov["doc"], 1, "VI & NetApp overflow at %dpx: %s" % (vw, ov))
            self.assertEqual(ov["bad"], [], "VI & NetApp inner overflow at %dpx: %s" % (vw, ov))
            self.assertEqual(cdp.console_errors, [], "VI & NetApp JS errors at %dpx: %s" % (vw, cdp.console_errors))

            # Click "VMware reports" and verify landing on report index
            cdp.js("document.querySelector('.gl-report-links a[data-report-key=\"vmware\"]').click()")
            self.assertTrue(self._wait_for(cdp, "location.pathname === '/portal/reports/' && !!document.querySelector('#area-vmware.sa-area-target')"))
            land = cdp.js("""(() => {
              const sec = document.getElementById('area-vmware');
              const r = sec.getBoundingClientRect();
              const st = getComputedStyle(sec);
              const tab = document.getElementById('t' + sec.getAttribute('data-tab'));
              return {
                hash: location.hash,
                checked: !!(tab && tab.checked),
                display: st.display,
                top: r.top,
                vh: window.innerHeight,
                outlineWidth: st.outlineWidth,
                marked: sec.classList.contains('sa-area-target')
              };
            })()""")
            self.assertEqual(land["hash"], "#area=vmware")
            self.assertTrue(land["checked"], land)
            self.assertNotEqual(land["display"], "none", land)
            self.assertTrue(land["marked"], land)
            self.assertGreaterEqual(land["top"], -2, land)
            self.assertLess(land["top"], land["vh"], land)
            self.assertNotEqual(land["outlineWidth"], "0px", land)
            ov2 = self._overflow(cdp)
            self.assertLessEqual(ov2["doc"], 1, "Reports overflow at %dpx: %s" % (vw, ov2))
            self.assertEqual(ov2["bad"], [], "Reports inner overflow at %dpx: %s" % (vw, ov2))
            self.assertEqual(cdp.console_errors, [], "Reports JS errors at %dpx: %s" % (vw, cdp.console_errors))

            # Click NetApp reports too
            cdp.call("Page.navigate", url=base + "/portal/ops")
            self.assertTrue(self._wait_for(cdp, "!!document.querySelector('.gl-gauge-head a[data-report-key=\"netapp\"]')"))
            cdp.js("document.querySelector('.gl-gauge-head a[data-report-key=\"netapp\"]').click()")
            self.assertTrue(self._wait_for(cdp, "location.pathname === '/portal/reports/' && !!document.querySelector('#area-network-and-storage.sa-area-target')"))

        # Viewer without Reports right sees zero report links on VI & NetApp
        cn_box[0] = LIMITED_CN
        cdp.console_errors.clear()
        cdp.call("Page.navigate", url=base + "/portal/ops")
        self.assertTrue(self._wait_for(cdp, "!!document.querySelector('.gl-head')"))
        time.sleep(0.3)
        cnt = cdp.js("document.querySelectorAll('a.gl-report-link').length")
        self.assertEqual(cnt, 0)
        # /portal/api/summary is intentionally 403 for a page-only viewer not in PORTAL_READERS.
        errs = [e for e in cdp.console_errors if "/portal/api/summary" not in e]
        self.assertEqual(errs, [])

    def test_1199_index_folded_unknown_and_reduced_motion(self):
        tmp = tempfile.mkdtemp(prefix="sa-virl-old-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        reports_dir = os.path.join(tmp, "reports")
        tabs = [dict(tab="Virtual & Compute", match=["VMware*"]), dict(tab="Storage", match=["NetApp*"])]
        html_old = _write_reports(reports_dir, _sample_reports(), tabs=tabs, theme="atlas", legacy_1199=True)
        # Only the heading can resolve this slug, even if a tab label has been shortened.
        html_old = html_old.replace('>Virtual &amp; Compute<span class="tn">', '>Virtual<span class="tn">')
        # Wrap the VMware section inside a closed <details> to prove landing opens folded parents.
        html_old = re.sub(
            r'(<section class="area a\d+[^"]*" data-tab="\d+" aria-labelledby="h-a\d+"><header><h2 id="h-a\d+">Virtual &amp; Compute .*?</section>)',
            r'<details id="fold-wrap"><summary>Folded area</summary>\1</details>',
            html_old,
            count=1,
            flags=re.S,
        )
        with open(os.path.join(reports_dir, "index.html"), "w", encoding="utf-8") as fh:
            fh.write(html_old)
        cn_box = [VIEWER_CN]
        base = self._start_server(reports_dir, [VIEWER_CN], cn_box)

        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          const scroll = Element.prototype.scrollIntoView;
          Element.prototype.scrollIntoView = function(options) {
            if (this.matches('section.area')) window.areaScroll = options.behavior;
            return scroll.call(this, options);
          };
        """)
        for width in (1280, 800):
            self._set_viewport(cdp, width)
            cdp.call("Page.navigate", url=base + "/portal/ops")
            link = """document.querySelector('.gl-report-links a[data-report-key="vmware"]')"""
            self.assertTrue(self._wait_for(cdp, "!!" + link))
            self.assertEqual(cdp.js(link + ".hash"), "#area=virtual-compute")
            cdp.js(link + ".click()")
            self.assertTrue(self._wait_for(cdp, "!!document.querySelector('section.area.sa-area-target')"))
            res = cdp.js("""(() => {
              const sec = document.querySelector('section.area.sa-area-target');
              const fold = document.getElementById('fold-wrap');
              const st = getComputedStyle(sec);
              return {
                foldOpen: !!(fold && fold.open),
                text: sec.querySelector('h2')?.textContent || '',
                reduced: matchMedia('(prefers-reduced-motion: reduce)').matches,
                behavior: window.areaScroll,
                scrollStyle: getComputedStyle(document.documentElement).scrollBehavior,
                transitionDuration: st.transitionDuration,
                outlineWidth: st.outlineWidth
              };
            })()""")
            self.assertTrue(res["foldOpen"], res)
            self.assertIn("Virtual & Compute", res["text"])
            self.assertTrue(res["reduced"], res)
            self.assertEqual(res["behavior"], "auto", res)
            self.assertEqual(res["scrollStyle"], "auto", res)
            self.assertEqual(res["transitionDuration"], "0s", res)
            self.assertNotEqual(res["outlineWidth"], "0px", res)
            self.assertEqual(cdp.console_errors, [])

        # Unknown area does nothing (no error, no scroll, All tab checked, no mark) on fresh load
        cdp.console_errors.clear()
        cdp.call("Page.navigate", url="about:blank")
        self._wait_for(cdp, "location.href === 'about:blank'")
        cdp.call("Page.navigate", url=base + "/portal/reports/#area=does-not-exist")
        self._wait_for(cdp, "document.readyState === 'complete' && !!document.getElementById('t0')")
        time.sleep(0.3)
        unk = cdp.js("""(() => ({
          scrollY: window.scrollY,
          allChecked: !!document.getElementById('t0')?.checked,
          marked: document.querySelectorAll('.sa-area-target').length
        }))()""")
        self.assertEqual(unk, {"scrollY": 0, "allChecked": True, "marked": 0})
        self.assertEqual(cdp.console_errors, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
