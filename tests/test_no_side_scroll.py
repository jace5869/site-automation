#!/usr/bin/env python3
"""Site-wide no-side-scroll gate (1.148.2, extended 1.153.0 for VI & NetApp tabs).

Renders every portal page and every VI & NetApp tab against the field_148 fixture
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
import zta_tracker as zt  # noqa: E402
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


def start_full_portal(centers=None, fixture=None):
    """Start full site_portal HTTP server against field_148 with all portal & wall routes enabled."""
    fx = rf.load_fixture(rf.FIXTURE_DIR)
    pcfg = fx["portal_config"]
    tmp = tempfile.mkdtemp(prefix="sa-noscroll-", dir=os.environ.get("TMPDIR"))
    data_dir = os.path.join(tmp, "data")
    rep_dir = os.path.join(tmp, "reports")
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(rep_dir, exist_ok=True)

    # Seed feedback files so /portal/wall/feedback and /portal/ops/feedback render populated rows
    fb_file = os.path.join(data_dir, "wall-feedback.jsonl")
    with open(fb_file, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": int(time.time()) - 300, "user": rf.CN, "area": "services", "ref": "Database", "text": "Layout check across 14 sites: check 800px wrapping cleanly."}) + "\n")
    ops_fb_file = os.path.join(data_dir, "ops-feedback.jsonl")
    with open(ops_fb_file, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": "fb151001", "at": int(time.time()) - 180, "user": rf.CN, "item_id": "tile-p1", "item_type": "tile", "item_title": "P1 ALERTS", "rating": "useful", "comment": "Readable across the room.", "layout": "split"}) + "\n")

    # Seed portal-grants.json and portal-grants-audit.jsonl so /portal/admin?tab=grants renders populated rows
    now_ts = time.time()
    with open(os.path.join(data_dir, "portal-grants.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "schema_version": 1,
            "saves": 3,
            "grants": [
                {
                    "id": "g_seed1", "target_type": "person", "account_kind": "standard",
                    "subject": "REID.MARCUS.T.1098234567", "display_name": "Reid, Marcus T.",
                    "cn": "REID.MARCUS.T.1098234567", "sam": "marcus.reid", "upn": "1098234567@mil",
                    "dn": "", "email": "marcus.reid@corp.example.mil", "member_count": None,
                    "roles": ["run"], "expiry": "8h", "expires_at_ts": now_ts + 5 * 3600,
                    "expires_at": _iso_dt(5 * 3600), "reason": "INC-04180: emergency patch window cover for Linux hosts",
                    "granted_by": rf.CN, "granted_at": _iso_dt(-3 * 3600), "self_grant": False,
                },
                {
                    "id": "g_seed2", "target_type": "group", "account_kind": "group",
                    "subject": "SITEA-NetOps-Oncall", "display_name": "SITEA-NetOps-Oncall",
                    "cn": "CN=SITEA-NetOps-Oncall,OU=Groups,DC=corp,DC=example,DC=mil", "sam": "SITEA-NetOps-Oncall",
                    "upn": "", "dn": "CN=SITEA-NetOps-Oncall,OU=Groups,DC=corp,DC=example,DC=mil",
                    "email": "", "member_count": 14, "roles": ["view", "run"], "expiry": "7d",
                    "expires_at_ts": now_ts + 6 * 86400, "expires_at": _iso_dt(6 * 86400),
                    "reason": "CHG-00912: weekend switch-port remediation shift across site links",
                    "granted_by": rf.CN, "granted_at": _iso_dt(-86400), "self_grant": False,
                },
                {
                    "id": "g_seed3", "target_type": "person", "account_kind": "sa",
                    "subject": "VANCE.ELENA.R.1044982103", "display_name": "Vance, Elena R. (SA)",
                    "cn": "VANCE.ELENA.R.1044982103", "sam": "elena.vance.sa", "upn": "",
                    "dn": "", "email": "elena.vance.sa@corp.example.mil", "member_count": None,
                    "roles": ["admin"], "expiry": "none", "expires_at_ts": None, "expires_at": "",
                    "reason": "ADM-0041: template access troubleshooting during AAP upgrade",
                    "granted_by": rf.CN, "granted_at": _iso_dt(-2 * 86400), "self_grant": False,
                },
            ],
        }, fh)
    with open(os.path.join(data_dir, "portal-grants-audit.jsonl"), "w", encoding="utf-8") as fh:
        for row in (
            {"event": "portal_grant_expired", "action": "expired", "actor": "SYSTEM", "at": _iso_dt(-9000), "display_name": "Morgan, Taylor A.", "subject": "MORGAN.TAYLOR.A.1022448811", "roles": ["approve"], "expiry": "8h", "reason": "INC-04165: primary approver cover", "self_grant": False},
            {"grant_id": "g_seed1", "event": "portal_grant_added", "action": "granted", "actor": rf.CN, "at": _iso_dt(-3600), "display_name": "Reid, Marcus T.", "subject": "REID.MARCUS.T.1098234567", "roles": ["run"], "expiry": "8h", "reason": "INC-04180: emergency patch window cover for Linux hosts", "self_grant": False},
            {"grant_id": "g_seed2", "event": "portal_grant_added", "action": "granted", "actor": rf.CN, "at": _iso_dt(-86400), "display_name": "SITEA-NetOps-Oncall", "subject": "SITEA-NetOps-Oncall", "roles": ["view", "run"], "expiry": "7d", "reason": "CHG-00912: weekend switch-port remediation shift across site links", "self_grant": False},
            {"grant_id": "g_seed3", "event": "portal_grant_added", "action": "granted", "actor": rf.CN, "at": _iso_dt(-2 * 86400), "display_name": "Vance, Elena R. (SA)", "subject": "VANCE.ELENA.R.1044982103", "roles": ["admin"], "expiry": "none", "reason": "ADM-0041: template access troubleshooting during AAP upgrade", "self_grant": False},
        ):
            fh.write(json.dumps(row) + "\n")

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
        "PORTAL_WALL_VIEW": "opsboard",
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
        "PORTAL_ZERO_TRUST": "1",
        "PORTAL_WALL_FEEDBACK": "1",
        "PORTAL_ADMINS": json.dumps([rf.CN]),
        "PORTAL_REQUESTERS": json.dumps([rf.CN]),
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
    health_reader = rf.FixtureSwisHealthReader(swis_client, opts=cfg.wall_health_opts)
    ad_db_wall = rf.FixtureAdDb(fx["ad"], now_fn=clock)
    health_board = wall_health.HealthBoard(cfg, lambda _d: None, ad_db=ad_db_wall, reader=health_reader)
    health_board._poll_swis(fixed_now - 70.0)
    health_board._poll_ad(fixed_now - 70.0)
    health_board.health_model(now=fixed_now - 70.0)
    health_board._poll_swis(fixed_now - 10.0)
    health_board._poll_ad(fixed_now - 10.0)
    health_board.health_model(now=fixed_now - 10.0)

    ad_sqlite = _seed_ad_sqlite(fx["ad"])
    zta_mem = sqlite3.connect(":memory:", check_same_thread=False)

    class _ZtaConn(object):
        db = zta_mem
        def cursor(self):
            return zta_mem.cursor()
        def commit(self):
            zta_mem.commit()
        def rollback(self):
            zta_mem.rollback()
        def close(self):
            pass

    zta_store = zt.ZtaStore(lambda: _ZtaConn(), mark="?")
    zta_store.ensure_schema()
    zta_fx = os.path.join(HERE, "fixtures", "zta_sample.xlsx")
    if os.path.isfile(zta_fx):
        with open(zta_fx, "rb") as _zf:
            zta_raw = _zf.read()
        code, preview = zta_store.preview_import(zta_raw, "zta_sample.xlsx")
        assert code == 200, preview
        code, applied = zta_store.apply_import(zta_raw, "zta_sample.xlsx", rf.CN, revision=preview["revision"])
        assert code == 200, applied
        snap_z = zta_store.snapshot(rf.CN, True, True)
        for idx_z, it_z in enumerate(snap_z["items"]):
            if it_z["status"] and idx_z % 3 != 0:
                zta_store.validate_item(it_z["id"], "Evidence reviewed against baseline.", rf.CN)
            if idx_z < 3:
                zta_store.add_note(it_z["id"], "Weekly review note: policy export confirmed with %s." % (it_z["service_org"] or "Org A"), rf.CN)
    static_dir = os.path.join(tmp, "static")
    shutil.copytree(os.path.join(FILES, "static"), static_dir)
    for name in ("admap.css", "admap.js", "world-land.js", "maplabel.js"):
        shutil.copy(os.path.join(ROOT, "roles", "ad_report", "files", "web", name), static_dir)

    # Patch AdDb._connect so AdLive & NetappLive use the in-memory 28-DC SQLite DB until stop()
    orig_ad_connect = sp.AdDb._connect
    sp.AdDb._connect = lambda self: ad_sqlite
    import test_portal_vinetapp_153 as _vn_fx
    if centers:
        cfg.wall_opts["site_pattern"] = _vn_fx.CENTER_PATTERN
        view = _vn_fx.center_view(centers, fixed_now, unassigned=True)
        for source in view["sources"].values():
            if source["kind"] == "vcenter":
                snap = source["snap"]
                for i in range(10):
                    vm = dict(snap["vms"][1], id="extra-%d" % i, name="app-extra-%d" % i)
                    snap["vms"].append(vm)
                    for store in snap["datastores"]:
                        store["vm_ids"].insert(0, vm["id"])
        collector = type("Collector", (), {"view": lambda self: view})()
    _, _, _nal_shown = _vn_fx.make_rich_fixture(now=fixed_now, include_perf=True)

    class _FakeNal(object):
        def __init__(self_inner):
            self_inner.lock = threading.Condition()
            self_inner.reading = False
            self_inner.model = _nal_shown
            self_inner.stale = ""
            self_inner.read_at = fixed_now - 600
        def viewed(self_inner):
            pass
        def tab_soon(self_inner):
            pass
        def expand(self_inner, cn, run):
            return {"on": True, "why": "", "fixed_run": "", "template": "NetApp - expand a volume", "job_type": True}
        def shown_model(self_inner, m, cn, view=None):
            return _nal_shown

    fake_nal = _FakeNal()
    try:
        wall = sp.WallLive(cfg, portal.log, nal=fake_nal, collector=collector, fleet=fleet_reader, health=health_board)
        wall.model(fixed_now - 70.0)
        wall.model(fixed_now - 10.0)
        handler_cls = sp.make_handler(cfg, portal, static_dir, wall=wall, nal=fake_nal, zta_store=zta_store)

        srv = sp.PortalServer(("127.0.0.1", 0), handler_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]
    except Exception:
        sp.AdDb._connect = orig_ad_connect
        raise

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    _no_redir = urllib.request.build_opener(_NoRedirect)

    class Front(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path[len("/portal"):] if self.path.startswith("/portal/") else ("/" if self.path == "/portal" else self.path)
            answer = fixture(path, cfg, portal) if fixture else None
            if answer is not None:
                code, payload = answer
                page = isinstance(payload, str)
                body = (payload if page else json.dumps(payload)).encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8" if page else "application/json")
                self.send_header("Content-Security-Policy", sp.PAGE_CSP)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": rf.DN, "Host": self.headers.get("Host") or "127.0.0.1"}
            if self.headers.get("If-None-Match"):
                hdrs["If-None-Match"] = self.headers["If-None-Match"]
            req = urllib.request.Request(inner + path, headers=hdrs)
            try:
                with _no_redir.open(req, timeout=30) as f:
                    code, body, hd = f.status, f.read(), f.headers
            except urllib.error.HTTPError as e:
                code, body, hd = e.code, e.read(), e.headers
            self.send_response(code)
            for k in ("Content-Type", "Content-Security-Policy", "ETag", "Cache-Control", "Location"):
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
        try:
            zta_mem.close()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    return "http://127.0.0.1:%d" % front.server_address[1], stop


PAGES = [
    ("portal_home", "/portal/", "!!(document.querySelector('main'))"),
    ("portal_jobs", "/portal/jobs", "!!(document.querySelector('main'))"),
    ("portal_approvals", "/portal/approvals", "!!(document.querySelector('main'))"),
    ("portal_ad", "/portal/ad", "!!(document.querySelector('#ad .adp-mx-tbl tbody tr'))"),
    ("portal_ops_overview", "/portal/ops?freeze=1#overview", "!!(document.querySelector('#vi-netapp .gl-verdict'))"),
    ("portal_ops_vmware", "/portal/ops?freeze=1#vmware", "!!(document.querySelector('a.gl-tab[data-tab=\"vmware\"][aria-selected=\"true\"]') && document.querySelectorAll('#vi-netapp [data-pane=\"vmware\"] .gl-csec').length >= 1)"),
    ("portal_ops_netapp", "/portal/ops?freeze=1#netapp", "!!(document.querySelector('a.gl-tab[data-tab=\"netapp\"][aria-selected=\"true\"]') && document.querySelectorAll('#vi-netapp [data-pane=\"netapp\"] .gl-csec').length >= 1)"),
    ("portal_ops_whatbreaks", "/portal/ops?freeze=1#whatbreaks", "!!(document.querySelector('.gl-sheet:not([hidden])') || document.querySelector('#vi-netapp .gl-verdict'))"),
    ("portal_ops_feedback", "/portal/ops/feedback", "!!(document.querySelector('.fbtab'))"),
    ("portal_sitemap", "/portal/sitemap", "document.querySelectorAll('.sm-all-site, .sm-item, .sm-tbl tbody tr').length > 0"),
    ("portal_access", "/portal/access", "!!(document.querySelector('#my-access, main'))"),
    ("portal_zta_overview", "/portal/zta", "document.querySelectorAll('#zta-app .zta-mx-row').length === 7"),
    ("portal_zta_review", "/portal/zta?tab=review", "document.querySelectorAll('#zta-app table.zta-tbl.review tbody tr').length >= 10"),
    ("portal_zta_audit", "/portal/zta?tab=audit", "document.querySelectorAll('#zta-app table.zta-tbl.audit tbody tr').length >= 5"),
    ("portal_zta_tech", "/portal/zta?tab=tech", "document.querySelectorAll('#zta-app table.zta-tbl.tech tbody tr').length >= 10"),
    ("portal_admin", "/portal/admin", "!!(document.querySelector('main'))"),
    ("portal_admin_access", "/portal/admin?tab=grants", "!!(document.querySelector('#acx-query'))"),
    ("portal_feedback", "/portal/wall/feedback", "!!(document.querySelector('.fbtab'))"),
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


DRAWERS = [
    (
        "ad_page_site_drawer",
        "/portal/ad",
        "!!(document.querySelector('.adp-callout, .adp-mx-site-btn'))",
        "(() => { const el = Array.from(document.querySelectorAll('.adp-callout, .adp-mx-site-btn')).find(e => e.getBoundingClientRect().width > 0); if (el) el.dispatchEvent(new MouseEvent('click', {bubbles: true})); return !!el; })()",
        "!!(document.querySelector('#adp-drw-back.on .adp-drw'))",
        "#adp-drw-back.on .adp-drw",
        "#adp-drw-back.on .adp-drw .adp-drw-x",
    ),
    (
        "sitemap_drawer",
        "/portal/sitemap",
        "document.querySelectorAll('.sm-all-site, .sm-item, .sm-tbl tbody tr').length > 0",
        "(() => { const el = Array.from(document.querySelectorAll('.sm-all-site, .sm-item, .sm-tbl tbody tr')).find(e => e.getBoundingClientRect().width > 0); if (el) el.click(); return !!el; })()",
        "!!(document.querySelector('.sm-drw'))",
        ".sm-drw",
        ".sm-drw .sm-drw-x",
    ),
    (
        "zta_detail_drawer",
        "/portal/zta?tab=review",
        "document.querySelectorAll('#zta-app table.zta-tbl.review tbody tr').length >= 5",
        "(() => { const r = document.querySelector('#zta-app table.zta-tbl.review tbody tr'); if (r) r.click(); return !!r; })()",
        "!!(document.querySelector('.zta-drw .zta-val-box'))",
        ".zta-drw",
        ".zta-drw .zta-drw-x",
    ),
]

DRAWER_CHECK_JS = r"""((boxSel, closeSel, vpW, vpH) => {
  const box = document.querySelector(boxSel);
  if (!box) return {ok: false, why: 'drawer box missing: ' + boxSel};
  const br = box.getBoundingClientRect();
  if (br.width < 20 || br.height < 20) return {ok: false, why: 'drawer box not visible'};
  let closeEl = null;
  if (closeSel === 'CLOSE_BTN') {
    closeEl = Array.from(box.querySelectorAll('button')).find(b => /close/i.test((b.textContent || '') + ' ' + (b.getAttribute('aria-label') || '')));
  } else {
    closeEl = document.querySelector(closeSel);
  }
  if (!closeEl) return {ok: false, why: 'close button missing: ' + closeSel};
  const cr = closeEl.getBoundingClientRect();
  if (cr.width < 10 || cr.height < 10) return {ok: false, why: 'close button not visible'};
  const issues = [];
  if (br.left < -1.5 || br.right > vpW + 1.5) issues.push(`drawer out of viewport x=[${Math.round(br.left)},${Math.round(br.right)}] vpW=${vpW}`);
  if (cr.left < br.left - 1.5 || cr.right > br.right + 1.5 || cr.top < br.top - 1.5 || cr.bottom > br.bottom + 1.5) {
    issues.push(`close outside drawer close=[${Math.round(cr.left)},${Math.round(cr.top)},${Math.round(cr.right)},${Math.round(cr.bottom)}] box=[${Math.round(br.left)},${Math.round(br.top)},${Math.round(br.right)},${Math.round(br.bottom)}]`);
  }
  if (cr.left < -0.5 || cr.right > vpW + 1.5 || cr.top < -0.5 || cr.bottom > vpH + 1.5) {
    issues.push(`close off-screen close=[${Math.round(cr.left)},${Math.round(cr.top)},${Math.round(cr.right)},${Math.round(cr.bottom)}] vp=${vpW}x${vpH}`);
  }
  return {ok: issues.length === 0, why: issues.join('; ')};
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

        for did, path, wait_js, open_js, open_wait_js, box_sel, close_sel in DRAWERS:
            for theme in ("light", "dark"):
                for width in (1280, 800):
                    cdp.set_viewport(width, 900)
                    cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])
                    cdp.go(base + path)
                    cdp.js("try { localStorage.setItem('portal_theme', %s); document.documentElement.setAttribute('data-theme', %s); } catch(e){}" % (json.dumps(theme), json.dumps(theme)))
                    ok = cdp.wait_js(wait_js, timeout=15)
                    self.assertTrue(ok, "Timed out waiting for %s (%s) [%s, %dpx]" % (did, path, theme, width))
                    time.sleep(0.2)
                    clicked = cdp.js(open_js)
                    self.assertTrue(clicked, "Could not trigger drawer %s [%s, %dpx]" % (did, theme, width))
                    opened = cdp.wait_js(open_wait_js, timeout=10)
                    self.assertTrue(opened, "Drawer %s did not open [%s, %dpx]" % (did, theme, width))
                    time.sleep(0.25)
                    dchk = cdp.js("%s(%s, %s, %d, %d)" % (DRAWER_CHECK_JS, json.dumps(box_sel), json.dumps(close_sel), width, 900))
                    self.assertIsInstance(dchk, dict, (did, theme, width, dchk))
                    if not dchk.get("ok"):
                        failures.append((did, path, theme, width, [{"kind": "drawer-close", "sel": box_sel, "scrollW": 0, "clientW": width, "overflowX": "", "text": dchk.get("why", "")}]))
                    res = cdp.js("%s(%d)" % (CHECK_JS, width))
                    self.assertIsInstance(res, dict, (did, theme, width, res))
                    offs = res.get("offenders") or []
                    if offs:
                        failures.append((did, path, theme, width, offs))

        if failures:
            lines = ["Site-wide no-side-scroll gate failed:"]
            for pid, path, theme, width, offs in failures:
                lines.append("  %s (%s) [%s, %dpx]:" % (pid, path, theme, width))
                for o in offs[:10]:
                    lines.append("    - %-16s %-32s scroll=%s client=%s ovx=%s %r" % (
                        o["kind"], o["sel"], o["scrollW"], o["clientW"], o["overflowX"], o["text"]
                    ))
            self.fail("\n".join(lines))

    def test_vi_center_drill_down(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, stop = start_full_portal(centers=5)
        self.addCleanup(stop)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        for width in (1280, 800):
            for theme in ("light", "dark"):
                cdp.set_viewport(width, 900)
                cdp.go(base + "/portal/ops?freeze=1#vmware")
                cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-pane=\"vmware\"] .gl-csec[data-vn-key^=\"vm-sec:\"]').length === 6"))
                cdp.js("document.querySelectorAll('[data-pane=\"vmware\"] .gl-fold').forEach(b => { if (b.getAttribute('aria-expanded') === 'false') b.click(); })")
                self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-pane=\"vmware\"] td.name a').length > 0"))
                cdp.js("document.querySelector('[data-pane=\"vmware\"] td.name a').click()")
                self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && !!document.querySelector('.gl-sheet .gl-chain')"))
                picked = cdp.js("document.querySelector('.gl-sheet h2')?.textContent || ''")
                self.assertTrue(picked)
                # Refresh keeps the open detail sheet intact
                cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
                cdp.js("Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click()")
                time.sleep(0.25)
                self.assertFalse(cdp.js("document.querySelector('.gl-sheet').hidden"))
                self.assertEqual(cdp.js("document.querySelector('.gl-sheet h2')?.textContent || ''"), picked)
                self.assertEqual(cdp.js("%s(%d)" % (CHECK_JS, width))["offenders"], [], (width, theme, "vmware-sheet"))
                cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden"))

                cdp.go(base + "/portal/ops?freeze=1#whatbreaks")
                cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && !!document.querySelector('.gl-sheet .gl-chain')"))
                self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').getAnimations().every(a => a.playState === 'finished')"))
                self.assertEqual(cdp.js("%s(%d)" % (CHECK_JS, width))["offenders"], [], (width, theme, "whatbreaks"))
                cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden"))

    def test_no_side_scroll_vi_netapp_all_5_sizes(self):
        """1.153.0 / 1.189.0: Cover /portal/ops (Overview, VMware, NetApp, #whatbreaks, and wall view) at all 5 sizes: 800, 1280, 1920, 2560, 3840."""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, stop = start_full_portal()
        self.addCleanup(stop)
        cdp = rf.CdpClient(browser, width=1280, height=800)
        self.addCleanup(cdp.close)

        sizes = [
            (800, 900, False),
            (1280, 800, False),
            (1920, 1080, True),
            (2560, 1440, True),
            (3840, 2160, True),
        ]
        tabs = [
            ("overview", "", "!!document.querySelector('#vi-netapp .gl-verdict')"),
            ("vmware", "", "!!(document.querySelector('a.gl-tab[data-tab=\"vmware\"][aria-selected=\"true\"]') && document.querySelectorAll('[data-pane=\"vmware\"] .gl-csec').length >= 1)"),
            ("netapp", "", "!!(document.querySelector('a.gl-tab[data-tab=\"netapp\"][aria-selected=\"true\"]') && document.querySelectorAll('[data-pane=\"netapp\"] .gl-csec').length >= 1)"),
            ("whatbreaks", "", "!!(document.querySelector('.gl-sheet:not([hidden]) .gl-chain'))"),
        ]
        failures = []
        for tab, extra_qs, wait_js in tabs:
            hash_tab = "overview" if tab.startswith("overview") else tab
            for width, height, tv in sizes:
                path = "/portal/ops?freeze=1%s%s#%s" % ("&tv=1" if tv else "", extra_qs, hash_tab)
                eff_wait = "document.documentElement.classList.contains('gl-wall') && !!document.querySelector('.a-wall')" if tv else wait_js
                for theme in ("light", "dark"):
                    cdp.set_viewport(width, height)
                    cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])
                    cdp.go(base + path)
                    cdp.js("try { localStorage.setItem('portal_theme', %s); document.documentElement.setAttribute('data-theme', %s); } catch(e){}" % (json.dumps(theme), json.dumps(theme)))
                    ok = cdp.wait_js(eff_wait, timeout=15)
                    self.assertTrue(ok, "Timed out waiting for /portal/ops#%s (%s, %dx%d)" % (tab, theme, width, height))
                    if not tv:
                        self.assertTrue(cdp.js("document.querySelector('#vi-netapp').textContent.includes('Read-only')"))
                    self.assertFalse(cdp.js("!!document.querySelector('[data-ops-act], #ops-maint-modal, #vi-netapp .ops-sel-zone')"))
                    time.sleep(0.2)
                    res = cdp.js("%s(%d)" % (CHECK_JS, width))
                    self.assertIsInstance(res, dict, (tab, theme, width, res))
                    offs = res.get("offenders") or []
                    if offs:
                        failures.append((tab, path, theme, width, height, offs))
        if failures:
            lines = ["VI & NetApp 5-size no-side-scroll gate failed:"]
            for tab, path, theme, width, height, offs in failures:
                lines.append("  ops-%s (%s) [%s, %dx%d]:" % (tab, path, theme, width, height))
                for o in offs[:10]:
                    lines.append("    - %-16s %-32s scroll=%s client=%s ovx=%s %r" % (
                        o["kind"], o["sel"], o["scrollW"], o["clientW"], o["overflowX"], o["text"]
                    ))
            self.fail("\n".join(lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
