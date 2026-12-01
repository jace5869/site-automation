#!/usr/bin/env python3
"""Site-wide no-side-scroll gate (1.148.2).

Renders every portal page and every ANCC wall view against the field_148 fixture
in headless Chrome across light + dark themes and 1280 + 800 viewports. Fails
and prints every element where document or container has horizontal overflow
(scrollWidth > clientWidth + 1) or clipped non-ellipsis overflowing content.
"""
import datetime
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")

sys.path[:0] = [
    os.path.join(ROOT, "plugins", "module_utils"),
    os.path.join(ROOT, "plugins", "filter"),
    FILES,
    HERE,
]

import site_portal as sp  # noqa: E402
import wall_health  # noqa: E402
import ad_db_filters as dbf  # noqa: E402
import ansible.module_utils  # noqa: E402
import site_report_db  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_report_db", site_report_db)
ansible.module_utils.site_report_db = site_report_db
sys.path.insert(0, os.path.join(ROOT, "roles", "ad_report", "library"))
import site_ad_db as adb  # noqa: E402

import render_field_148 as rf  # noqa: E402


def _sqlite_schema(sql):
    sql = sql.replace("CREATE TABLE IF NOT EXISTS", "CREATE TABLE")
    sql = re.sub(r"run_id BIGINT NOT NULL AUTO_INCREMENT", "run_id INTEGER", sql)
    sql = re.sub(r", KEY \w+ \([^)]*\)", "", sql)
    return sql.split(" ENGINE=")[0]


_AD_SQLITE = tuple(_sqlite_schema(c) for c in adb.CREATE)


class _LiteSqlite(object):
    """In-memory SQLite session matching site_ad_db's %s DB-API contract."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", detect_types=0, check_same_thread=False)
        for ddl in _AD_SQLITE:
            self.db.execute(ddl)

    def cursor(self):
        db = self.db

        class _Cur(object):
            lastrowid = None
            rows = ()

            def _sql(self, sql):
                return re.sub(r" ON DUPLICATE KEY UPDATE .*$", "", sql).replace("%s", "?")

            def _args(self, a):
                return tuple(x.strftime("%Y-%m-%d %H:%M:%S") if hasattr(x, "strftime") else x for x in a)

            def execute(self, sql, args=()):
                c = db.execute(self._sql(sql), self._args(args))
                self.lastrowid, self.rows = c.lastrowid, c.fetchall()
                return c.rowcount

            def executemany(self, sql, rows):
                db.executemany(self._sql(sql), [self._args(r) for r in rows])

            def fetchall(self):
                return self.rows

            def fetchone(self):
                return self.rows[0] if self.rows else None

        return _Cur()

    def commit(self):
        self.db.commit()

    def close(self):
        pass


def _seed_ad_sqlite(ad_doc):
    """Build an in-memory SQLite DB populated from field_148's 28-DC AD fixture."""
    db = _LiteSqlite()
    now_dt = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, second=0, microsecond=0)
    domain = ad_doc.get("domain") or "corp.example.mil"
    raw_dcs = list(ad_doc.get("dcs") or [])
    raw_links = list(ad_doc.get("links") or [])
    for idx in range(6):
        run_dt = now_dt - datetime.timedelta(minutes=30 * (5 - idx) + 2)
        iso_run = run_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        dcs = []
        rdcs = []
        probs = []
        for d in raw_dcs:
            sc = d["dc"].split(".")[0][2:6].upper() if len(d["dc"].split(".")[0]) >= 6 else "XA01"
            dcs.append({"dc": d["dc"], "domain": domain, "dns_host": d["dc"], "read": bool(d.get("read", True))})
            rdcs.append({"name": d["dc"], "domain": domain, "site": sc, "read": bool(d.get("repl_read", True))})
            if (d.get("now") or "") in ("critical", "warning"):
                probs.append({"dc": d["dc"], "domain": domain, "object": d["dc"], "severity": d.get("now"), "text": d.get("worst") or "DCDiag issue"})
        links = []
        for lk in raw_links:
            lag = float(lk.get("lag_min") or 8.0)
            ls = (run_dt - datetime.timedelta(minutes=lag)).strftime("%Y-%m-%dT%H:%M:%SZ")
            lf = (run_dt - datetime.timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ") if int(lk.get("failures") or 0) > 0 else ""
            links.append({
                "frm": lk["frm"], "to": lk["to"], "nc": lk["nc"], "domain": domain,
                "last_success": ls, "failures": int(lk.get("failures") or 0),
                "error": lk.get("error") or "", "last_failure": lf,
            })
        ad_in = {
            "report": {"status": "critical" if probs else "ok"},
            "dcs": dcs,
            "problems": probs,
            "repl": {"now": iso_run, "dcs": rdcs, "links": links},
        }
        payload = dbf.ad_db_payload(ad_in, {"kind": "ad", "dcs": [{"dc": d["dc"]} for d in dcs]})
        adb.write(db, run_dt, 9100 + idx, 12, payload)
    db.commit()
    return db


def _iso_dt(delta_s=0):
    return datetime.datetime.fromtimestamp(time.time() + delta_s, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def start_full_portal():
    """Start full site_portal HTTP server against field_148 with all portal & wall routes enabled."""
    fx = rf.load_fixture(rf.FIXTURE_DIR)
    pcfg = fx["portal_config"]
    tmp = tempfile.mkdtemp(prefix="sa-noscroll-", dir=os.environ.get("TMPDIR"))
    data_dir = os.path.join(tmp, "data")
    rep_dir = os.path.join(tmp, "reports")
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(rep_dir, exist_ok=True)

    # Seed feedback file so /portal/wall/feedback renders populated rows
    fb_file = os.path.join(data_dir, "wall-feedback.jsonl")
    with open(fb_file, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": int(time.time()) - 300, "user": rf.CN, "area": "services", "ref": "Database", "text": "Layout check across 14 sites: check 800px wrapping cleanly."}) + "\n")

    # Seed reports dir for report link
    ad_rep_dir = os.path.join(rep_dir, "ad-health")
    os.makedirs(ad_rep_dir, exist_ok=True)
    with open(os.path.join(ad_rep_dir, "9105.html"), "w", encoding="utf-8") as fh:
        fh.write("<!doctype html><title>AD Report</title><p>Report placeholder</p>")
    with open(os.path.join(rep_dir, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"reports": [{"key": "ad-health/9105.html", "latest": "ad-health/9105.html", "when": _iso_dt(-120), "job": "9105", "live": "ad"}]}, fh)

    act_file = os.path.join(tmp, "actions.json")
    with open(act_file, "w", encoding="utf-8") as fh:
        json.dump({
            "actions": {
                "health_check": {
                    "title": "Daily health check",
                    "area": "Health",
                    "aap": {"type": "job", "name": "Daily health"},
                    "description": {"does": "Read-only daily health check across infrastructure endpoints."},
                    "summary": "Check daily health.",
                },
                "ad_health": {
                    "title": "AD health check",
                    "area": "Active Directory",
                    "aap": {"type": "job", "name": "Active Directory - health check"},
                    "description": {"does": "Collects DC replication state across all AD sites."},
                    "summary": "Check AD replication.",
                },
            }
        }, fh)

    env = {
        "PORTAL_LISTEN": "127.0.0.1:0",
        "PORTAL_PATH": "/portal/",
        "PORTAL_DATA": data_dir,
        "PORTAL_REPORTS": rep_dir,
        "PORTAL_ACTIONS": act_file,
        "PORTAL_AAP_URL": "http://127.0.0.1:9",
        "PORTAL_AAP_TOKEN": "tok",
        "PORTAL_TITLE": "Site portal",
        "PORTAL_TIME_ZONE": pcfg.get("time_zone") or "Europe/Berlin",
        "PORTAL_WALL": "1",
        "PORTAL_WALL_TITLE": pcfg.get("title") or "ANCC",
        "PORTAL_WALL_ENCLAVE": pcfg.get("enclave") or "ENCLAVE-N",
        "PORTAL_WALL_VIEW": "lights",
        "PORTAL_WALL_TEST": "1",
        "PORTAL_WALL_PREVIEW": "0",
        "PORTAL_WALL_OPTS": json.dumps(pcfg.get("wall_opts") or {}),
        "PORTAL_WALL_MONITOR_OPTS": {
            "swis_url": "https://swis.corp.example.mil:17774",
            "service_from": (pcfg.get("wall_opts") or {}).get("service_from", "group:svc_*"),
            "site_from": (pcfg.get("wall_opts") or {}).get("site_from", "group:loc_*"),
        },
        "PORTAL_SWIS_LOGIN": json.dumps({"user": "svc_swis_ro", "password": "x"}),
        "PORTAL_WALL_HEALTH": "1",
        "PORTAL_SITE_MAP": "1",
        "PORTAL_SITE_MAP_COORDS": json.dumps(pcfg.get("portal_site_map_coords") or {}),
        "PORTAL_SITE_MAP_LINKS": pcfg.get("portal_site_map_links") or [],
        "PORTAL_OPERATIONS": "1",
        "PORTAL_NETAPP": "1",
        "PORTAL_AD": "1",
        "PORTAL_REPORT_DB": json.dumps({"host": "127.0.0.1", "user": "report_reader", "database": "site_reports"}),
        "PORTAL_MY_ACCESS": "1",
        "PORTAL_WALL_FEEDBACK": "1",
        "PORTAL_ADMINS": json.dumps([rf.CN]),
        "PORTAL_RUNNERS": json.dumps([rf.CN]),
        "PORTAL_VIEWERS": json.dumps([rf.CN]),
        "PORTAL_APPROVERS": json.dumps([rf.CN]),
    }
    cfg = sp.Config(env)
    portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
    portal.aap.ready = ""

    fixed_now = time.time()
    clock = lambda: time.time()
    swis_client = rf.FakeSwisClient(fx["solarwinds"], now_fn=clock)
    fleet_reader = rf.FixtureFleetReader(swis_client, cfg.wall_fleet_opts, now_fn=clock)
    collector = rf.FixtureCollector(fx["vcenters"], now_fn=clock)
    health_reader = rf.FixtureSwisHealthReader(swis_client, netmap_opts=getattr(cfg, "netmap_opts", None), opts=cfg.wall_health_opts)
    ad_db_wall = rf.FixtureAdDb(fx["ad"], now_fn=clock)
    health_board = wall_health.HealthBoard(cfg, lambda _d: None, ad_db=ad_db_wall, reader=health_reader)
    health_board._poll_swis(fixed_now - 70.0)
    health_board._poll_ad(fixed_now - 70.0)
    health_board.health_model(now=fixed_now - 70.0)
    health_board._poll_swis(fixed_now - 10.0)
    health_board._poll_ad(fixed_now - 10.0)
    health_board.health_model(now=fixed_now - 10.0)

    ad_sqlite = _seed_ad_sqlite(fx["ad"])
    static_dir = os.path.join(tmp, "static")
    shutil.copytree(os.path.join(FILES, "static"), static_dir)
    for role, names in (("ad_report", ("admap.css", "admap.js")), ("netmap_report", ("world-land.js", "maplabel.js"))):
        for nm in names:
            src_f = os.path.join(ROOT, "roles", role, "files", "web", nm)
            if os.path.exists(src_f):
                shutil.copy(src_f, static_dir)

    # Patch AdDb._connect so AdLive & NetappLive use the in-memory 28-DC SQLite DB until stop()
    orig_ad_connect = sp.AdDb._connect
    sp.AdDb._connect = lambda self: ad_sqlite
    try:
        wall = sp.WallLive(cfg, portal.log, nal=None, collector=collector, fleet=fleet_reader, health=health_board)
        wall.model(fixed_now - 70.0)
        wall.model(fixed_now - 10.0)
        handler_cls = sp.make_handler(cfg, portal, static_dir, wall=wall)

        srv = sp.PortalServer(("127.0.0.1", 0), handler_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]
    except Exception:
        sp.AdDb._connect = orig_ad_connect
        raise

    class Front(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path[len("/portal"):] if self.path.startswith("/portal/") else ("/" if self.path == "/portal" else self.path)
            hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": rf.DN, "Host": self.headers.get("Host") or "127.0.0.1"}
            if self.headers.get("If-None-Match"):
                hdrs["If-None-Match"] = self.headers["If-None-Match"]
            req = urllib.request.Request(inner + path, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=30) as f:
                    code, body, hd = f.status, f.read(), f.headers
            except urllib.error.HTTPError as e:
                code, body, hd = e.code, e.read(), e.headers
            self.send_response(code)
            for k in ("Content-Type", "Content-Security-Policy", "ETag", "Cache-Control"):
                if hd.get(k):
                    self.send_header(k, hd[k])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
    threading.Thread(target=front.serve_forever, daemon=True).start()

    def stop():
        sp.AdDb._connect = orig_ad_connect
        for s in (front, srv):
            try:
                s.shutdown()
                s.server_close()
            except Exception:
                pass
        try:
            ad_sqlite.db.close()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    return "http://127.0.0.1:%d" % front.server_address[1], stop


PAGES = [
    ("portal_home", "/portal/", "!!(document.querySelector('main'))"),
    ("portal_jobs", "/portal/jobs", "!!(document.querySelector('main'))"),
    ("portal_approvals", "/portal/approvals", "!!(document.querySelector('main'))"),
    ("portal_ad", "/portal/ad", "!!(document.querySelector('#ad .adp-mx-tbl tbody tr'))"),
    ("portal_netapp", "/portal/netapp", "!!(document.querySelector('#netapp, main'))"),
    ("portal_esxi", "/portal/esxi", "!!(document.querySelector('#esxi, main'))"),
    ("portal_sitemap", "/portal/sitemap", "document.querySelectorAll('.sm-all-site, .sm-item, .sm-tbl tbody tr').length > 0"),
    ("portal_access", "/portal/access", "!!(document.querySelector('#my-access, main'))"),
    ("portal_admin", "/portal/admin", "!!(document.querySelector('main'))"),
    ("portal_feedback", "/portal/wall/feedback", "!!(document.querySelector('.fbtab'))"),
    ("wall_lights", "/portal/wall?view=lights&freeze=1", "!!(document.querySelector('.lmx-table tbody tr, .lmx-st-row, .ancc-lights-grid'))"),
    ("wall_monitor", "/portal/wall?view=monitor&freeze=1", "!!(document.querySelector('.fl-dcard, .fl-fold-row, .fl-empty'))"),
    ("wall_services", "/portal/wall?view=services&freeze=1", "document.querySelectorAll('.svc-row').length > 0"),
    ("wall_service_detail", "/portal/wall?view=services&service=database&freeze=1", "!!(document.querySelector('.svc-detail-hd') && document.querySelector('.svc-dt-tbl'))"),
    ("wall_cockpit", "/portal/wall?view=cockpit&freeze=1", "!!(document.querySelector('.kmain .panel, .kmain .gauge, .kmain .ctr'))"),
    ("wall_ad", "/portal/wall?view=ad&freeze=1", "!!(document.querySelector('.ad-mx-tbl tbody tr, .wh-kpi'))"),
    ("wall_vmware", "/portal/wall?view=vmware&freeze=1", "!!(document.querySelector('.av .card .cell, .av .card .gauge'))"),
    ("wall_storage", "/portal/wall?view=storage&freeze=1", "!!(document.querySelector('#wall .wall-stage, main'))"),
]

CHECK_JS = r"""((vpW) => {
  const offenders = [];
  const docEl = document.documentElement;
  const body = document.body;
  const docDiff = Math.max(docEl.scrollWidth - docEl.clientWidth, body ? (body.scrollWidth - window.innerWidth) : 0);
  if (docDiff > 1) {
    offenders.push({
      kind: 'document',
      sel: 'documentElement/body',
      scrollW: Math.max(docEl.scrollWidth, body ? body.scrollWidth : 0),
      clientW: Math.min(docEl.clientWidth, window.innerWidth),
      overflowX: getComputedStyle(docEl).overflowX,
      text: ''
    });
  }
  const desc = (el) => {
    const t = el.tagName.toLowerCase();
    const id = el.id ? '#' + el.id : '';
    const cls = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.')
      : '';
    return t + id + cls;
  };
  const isVis = (el) => {
    if (!el || el instanceof SVGElement) return false;
    const tag = el.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT' || tag === 'TEMPLATE') return false;
    if (el.closest('[aria-hidden="true"], .sr-only')) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  for (const el of document.querySelectorAll('*')) {
    if (!isVis(el)) continue;
    const cs = getComputedStyle(el);
    const ox = cs.overflowX;
    const diff = el.scrollWidth - el.clientWidth;
    if (el.clientWidth > 0 && diff > 1) {
      if (ox === 'auto' || ox === 'scroll') {
        offenders.push({
          kind: 'overflow-' + ox,
          sel: desc(el),
          scrollW: Math.round(el.scrollWidth),
          clientW: Math.round(el.clientWidth),
          overflowX: ox,
          text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60)
        });
      } else if ((ox === 'hidden' || ox === 'clip') && cs.textOverflow !== 'ellipsis') {
        if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA') continue;
        // Skip full-document wrappers when already reported on document unless narrower
        offenders.push({
          kind: 'clipped',
          sel: desc(el),
          scrollW: Math.round(el.scrollWidth),
          clientW: Math.round(el.clientWidth),
          overflowX: ox,
          text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60)
        });
      } else if (ox === 'visible' && el !== docEl && el !== body) {
        if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA' || el.tagName === 'BUTTON' || el.tagName === 'SPAN' || el.tagName === 'TD' || el.tagName === 'TH') {
          // Only flag inline/table/button if its box actually protrudes past viewport
          const r = el.getBoundingClientRect();
          if (r.right <= vpW + 1.5) continue;
        }
        offenders.push({
          kind: 'overflow-visible',
          sel: desc(el),
          scrollW: Math.round(el.scrollWidth),
          clientW: Math.round(el.clientWidth),
          overflowX: ox,
          text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60)
        });
      }
    }
    const r = el.getBoundingClientRect();
    if (r.right > vpW + 1.5) {
      let clipped = false, p = el.parentElement;
      while (p && p !== body && p !== docEl) {
        const pcs = getComputedStyle(p);
        if (['auto', 'scroll', 'hidden', 'clip'].includes(pcs.overflowX) && p.getBoundingClientRect().right <= vpW + 1.5) {
          clipped = true; break;
        }
        p = p.parentElement;
      }
      if (!clipped) {
        offenders.push({
          kind: 'past-viewport',
          sel: desc(el),
          scrollW: Math.round(r.right),
          clientW: vpW,
          overflowX: ox,
          text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60)
        });
      }
    }
    if (offenders.length >= 25) break;
  }
  return {docDiff, offenders};
})"""


class SiteWideNoSideScroll(unittest.TestCase):
    def test_no_side_scroll_every_page_light_dark_1280_800(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, stop = start_full_portal()
        self.addCleanup(stop)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)

        failures = []
        for pid, path, wait_js in PAGES:
            for theme in ("light", "dark"):
                for width in (1280, 800):
                    cdp.set_viewport(width, 900)
                    cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])
                    cdp.go(base + path)
                    cdp.js("try { localStorage.setItem('portal_theme', %s); document.documentElement.setAttribute('data-theme', %s); } catch(e){}" % (json.dumps(theme), json.dumps(theme)))
                    ok = cdp.wait_js(wait_js, timeout=15)
                    self.assertTrue(ok, "Timed out waiting for %s (%s) [%s, %dpx]" % (pid, path, theme, width))
                    # Wait briefly for secondary async panels / redraws
                    time.sleep(0.25)
                    if pid == "portal_feedback":
                        txt = cdp.js("document.body ? document.body.innerText : ''") or ""
                        self.assertNotIn("Not for you", txt, "portal_feedback returned 403")
                    res = cdp.js("%s(%d)" % (CHECK_JS, width))
                    self.assertIsInstance(res, dict, (pid, theme, width, res))
                    offs = res.get("offenders") or []
                    if offs:
                        failures.append((pid, path, theme, width, offs))

        if failures:
            lines = ["Site-wide no-side-scroll gate failed:"]
            for pid, path, theme, width, offs in failures:
                lines.append("  %s (%s) [%s, %dpx]:" % (pid, path, theme, width))
                for o in offs[:10]:
                    lines.append("    - %-16s %-32s scroll=%s client=%s ovx=%s %r" % (
                        o["kind"], o["sel"], o["scrollW"], o["clientW"], o["overflowX"], o["text"]
                    ))
            self.fail("\n".join(lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
