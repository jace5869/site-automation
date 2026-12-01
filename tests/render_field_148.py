#!/usr/bin/env python3
"""Render real portal views against the field-shaped 1.148 fixture.

Starts the real site_portal server wired to the real Python API builders
(wall_fleet, wall_health, wall_model, ops_match) backed by
tests/fixtures/field_148/, drives headless Chromium over CDP at 1280x800 and
800x600 in light and dark themes, captures screenshots, builds one 2x2 montage
per view (montage-<view>.jpg), and writes SHAPE.txt and SHAPE.json.

Usage:
    TMPDIR=$HOME/.cache/sa-test-tmp PATH=$HOME/.cache/sa-venv222/bin:$PATH \\
        python3 tests/render_field_148.py
"""
import argparse
import base64
import datetime
import glob
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
FIXTURE_DIR = os.path.join(HERE, "fixtures", "field_148")
DEFAULT_OUT = os.path.join(os.path.expanduser("~/.cache/sa-test-tmp"), "shots-field-148")

for p in (FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import site_portal as sp  # noqa: E402
import site_swis  # noqa: E402
import wall_fleet  # noqa: E402
import wall_health  # noqa: E402

CN = "DOE.JANE.Q.1234567890"
DN = "CN=%s,OU=USA,OU=PKI,O=Example,C=US" % CN

VIEWS = [
    {
        "id": "lights",
        "label": "Lights",
        "path": "/portal/wall?view=lights&freeze=1",
        "wait_js": "!!(document.querySelector('.lmx-table tbody tr, .lmx-st-row, .ancc-lights-grid'))",
        "expect_data": True,
    },
    {
        "id": "monitor",
        "label": "Ops monitor",
        "path": "/portal/wall?view=monitor&freeze=1",
        "wait_js": "!!(document.querySelector('.fl-dcard, .fl-fold-row, .fl-empty'))",
        "expect_data": True,
    },
    {
        "id": "services",
        "label": "Services",
        "path": "/portal/wall?view=services&freeze=1",
        "wait_js": "document.querySelectorAll('.svc-row').length > 0",
        "expect_data": True,
    },
    {
        "id": "service_detail",
        "label": "Service detail",
        "path": "/portal/wall?view=services&service=database&freeze=1",
        "wait_js": "!!(document.querySelector('.svc-detail-hd') && document.querySelector('.svc-dt-tbl'))",
        "expect_data": True,
    },
    {
        "id": "cockpit",
        "label": "Cockpit",
        "path": "/portal/wall?view=cockpit&freeze=1",
        "wait_js": "!!(document.querySelector('.kmain .panel, .kmain .gauge, .kmain .ctr'))",
        "expect_data": True,
    },
    {
        "id": "ad",
        "label": "AD health",
        "path": "/portal/wall?view=ad&freeze=1",
        "wait_js": "!!(document.querySelector('.ad-mx-tbl tbody tr, .wh-kpi'))",
        "expect_data": True,
    },
    {
        "id": "sitemap",
        "label": "Site map",
        "path": "/portal/sitemap",
        "wait_js": "document.querySelectorAll('.sm-all-site, .sm-item, .sm-tbl tbody tr').length > 0",
        "expect_data": True,
    },
    {
        "id": "vmware",
        "label": "VMware/ESXi",
        "path": "/portal/wall?view=vmware&freeze=1",
        "wait_js": "!!(document.querySelector('.av .card .cell, .av .card .gauge'))",
        "expect_data": True,
    },
    {
        "id": "opsboard",
        "label": "Ops board",
        "path": "/portal/wall?view=opsboard&freeze=1",
        "wait_js": "document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row').length > 0",
        "expect_data": True,
    },
]

COMBOS = [
    (1280, 800, "light"),
    (1280, 800, "dark"),
    (800, 600, "light"),
    (800, 600, "dark"),
]


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_browser():
    for name in ("google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    for pat in (
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"),
        os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell"),
    ):
        hits = sorted(glob.glob(pat))
        if hits and os.access(hits[-1], os.X_OK):
            return hits[-1]
    return ""


def load_fixture(fixture_dir=FIXTURE_DIR):
    out = {}
    for name in ("solarwinds.json", "vcenters.json", "ad.json", "portal_config.json", "manifest.json"):
        with open(os.path.join(fixture_dir, name), encoding="utf-8") as fh:
            out[name[:-5]] = json.load(fh)
    return out


class FakeSwisClient(object):
    """In-memory SWIS client implementing site_swis.Client.query() / paged() over the fixture."""

    ENTITIES = [
        "Orion.Nodes",
        "Orion.WorldMap.Point",
        "Orion.Volumes",
        "Orion.NPM.Interfaces",
        "Orion.TopologyConnections",
        "Orion.Container",
        "Orion.ContainerMembers",
        "Orion.AlertActive",
        "Orion.AlertObjects",
        "Orion.AlertConfigurations",
        "Orion.HardwareHealth.HardwareItem",
    ]

    def __init__(self, sw_doc, now_fn=time.time, fail_alerts=False, fail_temps=False):
        self.url = "https://swis.corp.example.mil:17774"
        self.sw = sw_doc
        self.now_fn = now_fn
        self.fail_alerts = fail_alerts
        self.fail_temps = fail_temps
        self.calls = 0

    def _fresh_nodes(self):
        now = self.now_fn()
        rows = []
        for n in self.sw["nodes"]:
            age = n.get("LastSyncAgeS", 30)
            row = dict(n)
            row["LastSync"] = _iso(now - age)
            rows.append(row)
        return rows

    def _apply_slice(self, rows, swql):
        m_rows = re.search(r"\bWITH\s+ROWS\s+(\d+)\s+TO\s+(\d+)\b", swql, re.I)
        if m_rows:
            a, b = int(m_rows.group(1)), int(m_rows.group(2))
            return rows[max(0, a - 1):b]
        m_top = re.search(r"\bSELECT\s+TOP\s+(\d+)\b", swql, re.I)
        if m_top:
            return rows[:int(m_top.group(1))]
        return rows

    def query(self, swql, params=None):
        self.calls += 1
        params = params or {}
        q = " ".join(swql.split())
        low = q.lower()

        if "from metadata.entity" in low:
            wanted = set(params.get("names") or self.ENTITIES)
            return [{"FullName": e} for e in self.ENTITIES if e in wanted]

        if "from orion.npm.interfaces" in low:
            code = int(self.sw.get("interfaces_http_error") or 400)
            raise site_swis.SwisError(
                self.sw.get("interfaces_error_text") or ("SolarWinds could not run this query (HTTP %d)" % code),
                "query",
            )

        if "from orion.nodes" in low:
            rows = sorted(self._fresh_nodes(), key=lambda r: int(r["NodeID"]))
            if "n.nodeid >=" in low and "last" in params:
                last = int(params["last"])
                rows = [r for r in rows if int(r["NodeID"]) >= last]
            elif "n.nodeid >" in low and "last" in params:
                last = int(params["last"])
                rows = [r for r in rows if int(r["NodeID"]) > last]
            cp_matches = re.findall(r"N\.CustomProperties\.([A-Za-z_][A-Za-z0-9_]*)\s+AS\s+([A-Za-z_][A-Za-z0-9_]*)", q)
            if cp_matches:
                for r in rows:
                    for prop_name, alias in cp_matches:
                        if prop_name in r:
                            r[alias] = r[prop_name]
            return self._apply_slice(rows, q)

        if "from orion.alertactive" in low:
            if self.fail_alerts:
                raise site_swis.SwisError("Orion.AlertActive not read (simulated SWIS error)", "query")
            now = self.now_fn()
            rows = []
            for a in self.sw.get("alerts") or []:
                row = dict(a)
                if row.get("TriggeredAgeS") is not None:
                    row["TriggeredDateTime"] = _iso(now - float(row["TriggeredAgeS"]))
                rows.append(row)
            return self._apply_slice(rows, q)

        if "from orion.alertobjects" in low:
            if self.fail_alerts:
                raise site_swis.SwisError("Orion.AlertObjects not read (simulated SWIS error)", "query")
            rows = list(self.sw.get("alert_objects") or [])
            ids = set(int(x) for x in (params.get("ids") or []))
            if ids:
                rows = [r for r in rows if int(r.get("AlertObjectID", -1)) in ids]
            return self._apply_slice(rows, q)

        if "from orion.alertconfigurations" in low:
            rows = list(self.sw.get("alert_configurations") or [])
            ids = set(int(x) for x in (params.get("ids") or []))
            if ids:
                rows = [r for r in rows if int(r.get("AlertID", -1)) in ids]
            return self._apply_slice(rows, q)

        if "from orion.hardwarehealth.hardwareitem" in low:
            if self.fail_temps:
                raise site_swis.SwisError("Orion.HardwareHealth.HardwareItem not read (simulated SWIS error)", "query")
            rows = list(self.sw.get("hardware_health") or [])
            return self._apply_slice(rows, q)

        if "from orion.volumes" in low:
            rows = sorted(self.sw.get("volumes") or [], key=lambda r: int(r["VolumeID"]))
            return self._apply_slice(rows, q)

        if "from orion.topologyconnections" in low:
            rows = sorted(
                self.sw.get("topology") or [],
                key=lambda r: (int(r["SrcNodeID"]), int(r["DestNodeID"]), int(r["SrcInterfaceID"]), int(r["DestInterfaceID"])),
            )
            return self._apply_slice(rows, q)

        if "from orion.container " in low or low.endswith("from orion.container") or "from orion.container order" in low:
            rows = sorted(self.sw.get("containers") or [], key=lambda r: int(r["ContainerID"]))
            return self._apply_slice(rows, q)

        if "from orion.containermembers" in low:
            rows = list(self.sw.get("container_members") or [])
            if "orion.nodes" in low or str(params.get("node_type") or "").lower() == "orion.nodes":
                rows = [r for r in rows if str(r.get("MemberEntityType") or "").lower() == "orion.nodes"]
            rows.sort(key=lambda r: (int(r["ContainerID"]), int(r["MemberPrimaryID"])))
            if "container" in params and "member" in params:
                c0, m0 = int(params["container"]), int(params["member"])
                rows = [r for r in rows if (int(r["ContainerID"]), int(r["MemberPrimaryID"])) > (c0, m0)]
            return self._apply_slice(rows, q)

        raise site_swis.SwisError("Unsupported test SWQL: %s" % q[:120], "query")

    def paged(self, swql, order, params=None, page=1000, cap=None):
        out, start = [], 1
        while True:
            rows = self.query("%s ORDER BY %s WITH ROWS %d TO %d" % (swql, order, start, start + page - 1), params)
            out.extend(rows)
            if cap and len(out) >= cap:
                return out[:cap], len(out) > cap or len(rows) == page
            if len(rows) < page:
                return out, False
            start += page


class FixtureFleetReader(object):
    """wall_fleet.Reader stand-in executing real wall_fleet.read_nodes() and read_groups()."""

    def __init__(self, swis_client, opts, now_fn=time.time):
        self.client = swis_client
        self.opts = opts
        self.now_fn = now_fn
        self._snap = None

    def viewed(self):
        pass

    def snapshot(self):
        now = self.now_fn()
        if self._snap is None:
            at = now - 20.0
            owner_prop = str(self.opts.get("owner_property", "Owner") or "").strip()
            extra = [(owner_prop, "cp_owner", "owner custom property %s" % owner_prop)] if owner_prop else None
            rows, cut, notes = wall_fleet.read_nodes(self.client, self.opts, clock=lambda: at, extra_props=extra)
            groups = wall_fleet.read_groups(self.client, self.opts)
            alerts, alerts_why = wall_fleet.read_alerts(self.client, self.opts)
            temps, temps_why = wall_fleet.read_temperatures(self.client, self.opts, now=at)
            self._snap = {
                "state": "ok",
                "why": "",
                "at": at,
                "tried": at,
                "fail_since": None,
                "next_try": at + 60,
                "nodes": rows,
                "cut": cut,
                "notes": notes,
                "groups": groups,
                "groups_at": at,
                "groups_why": "",
                "alerts": alerts,
                "alerts_why": alerts_why,
                "alerts_at": at if alerts is not None else None,
                "temps": temps,
                "temps_why": temps_why,
                "temps_at": at if temps is not None else None,
                "reads": 1,
            }
        return self._snap


class FixtureSwisHealthReader(wall_health.SwisHealthReader):
    """Real SwisHealthReader wired to FakeSwisClient."""

    def __init__(self, swis_client, netmap_opts=None, opts=None):
        super().__init__("https://swis.corp.example.mil:17774", "svc_swis_ro", "x",
                         verify=False, netmap_opts=netmap_opts, opts=opts)
        self._fake_client = swis_client

    def _client(self):
        return self._fake_client


class FixtureAdDb(object):
    """AdDb stand-in returning the 28-DC AD fixture shifted to live_now."""

    def __init__(self, ad_doc, now_fn=time.time):
        self.ad = ad_doc
        self.now_fn = now_fn

    def read_wall(self, _template_id=0):
        now = self.now_fn()
        read_ts = now - float(self.ad.get("read_age_s") or 300)
        links = []
        for lk in self.ad.get("links") or []:
            lag_min = float(lk.get("lag_min") or 5.0)
            links.append({
                "frm": lk["frm"],
                "to": lk["to"],
                "nc": lk["nc"],
                "last_success": _iso(read_ts - int(lag_min * 60)),
                "failures": int(lk.get("failures") or 0),
                "error": lk.get("error") or "",
            })
        run = {
            "read_at": _iso(read_ts),
            "domain": self.ad.get("domain") or "corp.example.mil",
            "dcs": list(self.ad.get("dcs") or []),
            "links": links,
        }
        return run, ""


def _series(now, minutes, level, before):
    return [(now - 60 * m, level if m < minutes else before) for m in range(60, -1, -1)]


class FixtureCollector(object):
    """wall_live.Collector stand-in returning the two vCenters (one current, one 25m stale) and NO ONTAP."""

    def __init__(self, vc_doc, now_fn=time.time):
        self.vc_doc = vc_doc
        self.now_fn = now_fn

    def view(self):
        now = self.now_fn()
        sources = {}
        history = {}
        for vc in self.vc_doc.get("vcenters") or []:
            at = now - float(vc.get("age_s") or 25)
            key = vc["key"]
            snap = vc["snap"]
            sources[key] = {
                "kind": "vcenter",
                "name": vc["name"],
                "state": vc.get("state") or "ok",
                "why": vc.get("why") or "",
                "at": at,
                "tried": at,
                "next_try": None,
                "skipped": 0,
                "snap": snap,
                "fail_since": None,
            }
            for h in snap.get("hosts") or []:
                if h.get("cpu_pct") is not None:
                    history[(key, "host", h["name"], "cpu")] = _series(at, 0, h["cpu_pct"], h["cpu_pct"])
                if h.get("mem_pct") is not None:
                    history[(key, "host", h["name"], "mem")] = _series(at, 0, h["mem_pct"], h["mem_pct"])
            sh = vc.get("sustained_high") or {}
            if "host_mem" in sh:
                hm = sh["host_mem"]
                history[(key, "host", hm["name"], "mem")] = _series(at, hm["minutes"], hm["level"], hm["before"])
            if "vm_cpu" in sh:
                vmc = sh["vm_cpu"]
                history[(key, "vm", vmc["name"], "cpu")] = _series(at, vmc["minutes"], vmc["level"], vmc["before"])
        return {"sources": sources, "history": history}


def start_field_portal(fixture_dir=FIXTURE_DIR, fail_alerts=False, fail_temps=False, wall_opts_override=None):
    """Start the real site_portal server against the field_148 fixture.
    Returns (base_url, stop_fn, fixture_dict)."""
    fx = load_fixture(fixture_dir)
    pcfg = fx["portal_config"]
    wall_opts = dict(pcfg.get("wall_opts") or {})
    if isinstance(wall_opts_override, dict):
        wall_opts.update(wall_opts_override)
    tmp = tempfile.mkdtemp(prefix="sa-field148-", dir=os.environ.get("TMPDIR"))
    data_dir = os.path.join(tmp, "data")
    rep_dir = os.path.join(tmp, "reports")
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(rep_dir, exist_ok=True)
    act_file = os.path.join(tmp, "actions.json")
    with open(act_file, "w", encoding="utf-8") as fh:
        json.dump({"actions": {}}, fh)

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
        "PORTAL_WALL_OPTS": json.dumps(wall_opts),
        "PORTAL_WALL_MONITOR_OPTS": {
            "swis_url": "https://swis.corp.example.mil:17774",
            "service_from": wall_opts.get("service_from", "group:svc_*"),
            "site_from": wall_opts.get("site_from", "group:loc_*"),
            "owner_property": wall_opts.get("ops_board_owner_property", "Owner"),
        },
        "PORTAL_SWIS_LOGIN": json.dumps({"user": "svc_swis_ro", "password": "x"}),
        "PORTAL_WALL_HEALTH": "1",
        "PORTAL_SITE_MAP": "1",
        "PORTAL_SITE_MAP_COORDS": json.dumps(pcfg.get("portal_site_map_coords") or {}),
        "PORTAL_SITE_MAP_LINKS": pcfg.get("portal_site_map_links") or [],
        "PORTAL_OPERATIONS": "1",
        "PORTAL_NETAPP": "0",
        "PORTAL_AD": "0",
        "PORTAL_ADMINS": json.dumps([CN]),
        "PORTAL_RUNNERS": json.dumps([CN]),
        "PORTAL_VIEWERS": json.dumps([CN]),
        "PORTAL_APPROVERS": json.dumps([CN]),
    }
    cfg = sp.Config(env)
    portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
    portal.aap.ready = ""

    fixed_now = time.time()
    clock = lambda: time.time()

    swis_client = FakeSwisClient(fx["solarwinds"], now_fn=clock, fail_alerts=fail_alerts, fail_temps=fail_temps)
    fleet_reader = FixtureFleetReader(swis_client, cfg.wall_fleet_opts, now_fn=clock)
    collector = FixtureCollector(fx["vcenters"], now_fn=clock)
    health_reader = FixtureSwisHealthReader(swis_client, netmap_opts=getattr(cfg, "netmap_opts", None), opts=cfg.wall_health_opts)
    ad_db = FixtureAdDb(fx["ad"], now_fn=clock)
    health_board = wall_health.HealthBoard(cfg, lambda _d: None, ad_db=ad_db, reader=health_reader)

    # Warm up HealthBoard with two SWIS polls (so down_polls=2 confirms down nodes) + one AD poll
    health_board._poll_swis(fixed_now - 70.0)
    health_board._poll_ad(fixed_now - 70.0)
    health_board.health_model(now=fixed_now - 70.0)
    health_board._poll_swis(fixed_now - 10.0)
    health_board._poll_ad(fixed_now - 10.0)
    health_board.health_model(now=fixed_now - 10.0)

    wall = sp.WallLive(cfg, portal.log, nal=None, collector=collector, fleet=fleet_reader, health=health_board)
    wall.model(fixed_now - 70.0)
    wall.model(fixed_now - 10.0)

    static_dir = os.path.join(FILES, "static")
    srv = sp.PortalServer(("127.0.0.1", 0), sp.make_handler(cfg, portal, static_dir, wall=wall))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    inner = "http://127.0.0.1:%d" % srv.server_address[1]

    class Front(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path[len("/portal"):] if self.path.startswith("/portal/") else (
                "/" if self.path == "/portal" else self.path
            )
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": DN,
                "Host": self.headers.get("Host") or "127.0.0.1",
            }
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
        for s in (front, srv):
            try:
                s.shutdown()
                s.server_close()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    return "http://127.0.0.1:%d" % front.server_address[1], stop, fx


class CdpClient(object):
    """Minimal stdlib Chrome DevTools Protocol client capturing console/runtime errors & screenshots."""

    def __init__(self, browser, width=1280, height=800):
        self.prof = tempfile.mkdtemp(prefix="sa-cdp148-", dir=os.environ.get("TMPDIR"))
        args = [
            browser,
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--hide-scrollbars",
            "--remote-debugging-port=0",
            "--user-data-dir=" + self.prof,
            "--window-size=%d,%d" % (width, height),
            "about:blank",
        ]
        if not browser.endswith("chrome-headless-shell"):
            args.insert(1, "--headless=new")
        cdp_env = dict(os.environ, XDG_CONFIG_HOME=self.prof, XDG_CACHE_HOME=self.prof)
        self.p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=cdp_env)
        port_file, end, got = os.path.join(self.prof, "DevToolsActivePort"), time.time() + 30, ""
        while not got:
            if os.path.exists(port_file):
                with open(port_file, encoding="utf-8") as f:
                    got = f.read().strip()
            if not got and time.time() > end:
                self.close()
                raise RuntimeError("Chrome gave no DevTools port")
            time.sleep(0.1)
        port = int(got.split()[0])
        pages = json.load(urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=10))
        page = [t for t in pages if t.get("type") == "page"][0]
        ws_path = page["webSocketDebuggerUrl"].split(str(port), 1)[1]
        self.s = socket.create_connection(("127.0.0.1", port), timeout=45)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((
            "GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (ws_path, port, key)
        ).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.s.recv(1)
        assert b" 101 " in head.split(b"\r\n")[0], head
        self.n = 0
        self.console_errors = []
        self.call("Page.enable")
        self.call("Runtime.enable")
        self.call("Log.enable")

    def _read(self, n):
        b = bytearray()
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise RuntimeError("DevTools socket closed")
            b.extend(c)
        return bytes(b)

    def _frame(self):
        msg = bytearray()
        while True:
            b0, b1 = self._read(2)
            opcode = b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            if opcode == 0x8:
                raise RuntimeError("DevTools WebSocket closed by peer")
            if opcode == 0x9:
                # Pong
                mask = os.urandom(4)
                self.s.sendall(bytes([0x8A, 0x80 | len(payload)]) + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(payload)))
                continue
            msg.extend(payload)
            if b0 & 0x80:
                return bytes(msg)

    def _record_event(self, m):
        method = m.get("method")
        params = m.get("params") or {}
        if method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            parts = [str(a.get("value") if "value" in a else a.get("description") or a.get("type") or "")
                     for a in params.get("args") or []]
            self.console_errors.append("console.error: " + " ".join(parts)[:240])
        elif method == "Runtime.exceptionThrown":
            det = params.get("exceptionDetails") or {}
            exc = det.get("exception") or {}
            txt = exc.get("description") or det.get("text") or "uncaught exception"
            self.console_errors.append("exception: " + str(txt).splitlines()[0][:240])
        elif method == "Log.entryAdded":
            ent = params.get("entry") or {}
            if ent.get("level") == "error":
                url = str(ent.get("url") or "")
                if url.endswith("/favicon.ico"):
                    return
                txt = str(ent.get("text") or "")
                self.console_errors.append("log.error: %s%s" % (txt[:200], (" (" + url + ")") if url else ""))

    def call(self, method, **params):
        self.n += 1
        data = json.dumps({"id": self.n, "method": method, "params": params}).encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (
            bytes([0x80 | n]) if n < 126 else (
                bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536
                else bytes([0x80 | 127]) + struct.pack(">Q", n)
            )
        )
        self.s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))
        while True:
            m = json.loads(self._frame())
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError("%s: %s" % (method, m["error"]))
                return m.get("result", {})
            self._record_event(m)

    def js(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            det = r["exceptionDetails"]
            self.console_errors.append("eval-exc: " + str(det.get("text") or "")[:200])
            return None
        return r.get("result", {}).get("value")

    def set_viewport(self, w, h):
        self.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)

    def go(self, url, timeout=20):
        self.call("Page.navigate", url=url)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js("document.readyState === 'complete'"):
                time.sleep(0.15)
                return
            time.sleep(0.05)

    def wait_js(self, expr, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js(expr):
                return True
            time.sleep(0.08)
        return False

    def screenshot(self, out_png):
        res = self.call("Page.captureScreenshot", format="png", fromSurface=True)
        with open(out_png, "wb") as fh:
            fh.write(base64.b64decode(res["data"]))

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass
        try:
            os.killpg(self.p.pid, signal.SIGKILL)
        except Exception:
            pass
        try:
            self.p.wait(timeout=15)
        except Exception:
            pass
        shutil.rmtree(self.prof, ignore_errors=True)


MEASURE_JS = r"""((viewId, vpW, infraNames) => {
  const isVis = (el) => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0.5 && r.height > 0.5;
  };
  const visCount = (sel) => Array.from(document.querySelectorAll(sel)).filter(isVis).length;
  const descEl = (el) => {
    const tag = el.tagName.toLowerCase();
    const id = el.id ? '#' + el.id : '';
    const cls = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.')
      : '';
    return tag + id + cls;
  };

  // 1. Per-view counts of drawn rows / tiles
  const counts = {};
  const siteOrderDom = [];
  const rowLabels = [];
  let primaryDrawn = 0;
  if (viewId === 'lights') {
    counts.matrix_rows = visCount('.lmx-table tbody tr');
    counts.stacked_rows = visCount('.lmx-st-row');
    counts.cells = visCount('.lmx-cell, .lmx-site-pill');
    counts.not_up_rows = visCount('.lmx-nu-row');
    counts.fallback_rows = visCount('.ancc-mx-row');
    primaryDrawn = counts.matrix_rows + counts.stacked_rows + counts.fallback_rows;
    const rowEls = Array.from(document.querySelectorAll('.lmx-table tbody tr .lmx-svc-name, .lmx-st-row .lmx-svc-name')).filter(isVis);
    for (const el of rowEls) {
      const t = (el.textContent || '').trim();
      if (t) rowLabels.push(t);
    }
    const hdCodes = Array.from(document.querySelectorAll('.lmx-table thead th .lmx-site-code')).filter(isVis);
    if (hdCodes.length) {
      for (const el of hdCodes) {
        const t = (el.textContent || '').trim().toLowerCase();
        if (t && !siteOrderDom.includes(t)) siteOrderDom.push(t);
      }
    } else {
      for (const el of document.querySelectorAll('.lmx-st-row .lmx-site-pill')) {
        if (!isVis(el)) continue;
        const t = (el.textContent || '').trim().toLowerCase().split(/\s+/)[0];
        if (t && !siteOrderDom.includes(t)) siteOrderDom.push(t);
      }
    }
  } else if (viewId === 'monitor') {
    counts.swimlanes = visCount('.fl-dcard.fl-swim');
    counts.down_cards = visCount('.fl-dcard');
    counts.fold_rows = visCount('.fl-fold-row');
    counts.tiles = visCount('.fl-ntile');
    counts.sw_group_tile_tags = visCount('.fl-nt-src.is-sw[data-sw-group-tag]');
    primaryDrawn = counts.down_cards + counts.fold_rows;
  } else if (viewId === 'services') {
    counts.service_rows = visCount('.svc-row');
    counts.tiles = visCount('.svc-tile');
    primaryDrawn = counts.service_rows;
  } else if (viewId === 'service_detail') {
    counts.health_bars = visCount('.svcd-hbar, .svcd-shbar');
    counts.site_pills = visCount('.svcd-site-pill');
    counts.panes = visCount('.svcd-pane');
    counts.rows = visCount('.svc-dt-row');
    primaryDrawn = counts.panes + counts.rows;
    for (const el of document.querySelectorAll('.svcd-pane-code')) {
      if (!isVis(el)) continue;
      const t = (el.textContent || '').trim().toLowerCase();
      if (t && !siteOrderDom.includes(t)) siteOrderDom.push(t);
    }
  } else if (viewId === 'cockpit') {
    counts.panels = visCount('.kmain .panel');
    counts.gauges = visCount('.kmain .gauge');
    counts.counters = visCount('.kmain .ctr');
    counts.now_items = visCount('.now .item, .kmain .row');
    primaryDrawn = counts.panels + counts.gauges + counts.counters;
  } else if (viewId === 'ad') {
    counts.kpis = visCount('.wh-kpi');
    counts.matrix_rows = visCount('.ad-mx-tbl tbody tr');
    counts.matrix_cells = visCount('.ad-mx-tbl td .ad-mcell');
    counts.feeds = visCount('.wh-feed');
    primaryDrawn = counts.matrix_rows + counts.kpis;
  } else if (viewId === 'sitemap') {
    counts.site_items = visCount('.sm-item');
    counts.table_rows = visCount('.sm-tbl tbody tr');
    counts.map_pins = document.querySelectorAll('.sm-pin').length;
    counts.callout_layers = document.querySelectorAll('.sm-callout-layer').length;
    counts.callouts = document.querySelectorAll('.sm-callout').length;
    counts.all_grids = visCount('.sm-all-grid');
    counts.all_sites = visCount('.sm-all-site');
    counts.wan_cards = visCount('.sm-wan-card');
    counts.wan_grids = visCount('.sm-wan-grid');
    counts.wan_pairs = visCount('.sm-wan-item');
    counts.split_side = visCount('.sm-side');
    counts.warnings = visCount('.sm-warn-list li');
    primaryDrawn = counts.site_items + counts.all_sites + counts.table_rows;
    for (const el of document.querySelectorAll('.sm-all-code')) {
      if (!isVis(el)) continue;
      const t = (el.textContent || '').trim().toLowerCase();
      if (t && !siteOrderDom.includes(t)) siteOrderDom.push(t);
    }
  } else if (viewId === 'vmware') {
    counts.cards = visCount('.av .card');
    counts.host_cells = visCount('.av .cell');
    counts.gauges = visCount('.av .gauge');
    counts.counters = visCount('.av .big');
    primaryDrawn = counts.host_cells + counts.cards;
  } else if (viewId === 'opsboard') {
    counts.matrix_rows = visCount('table.ob-mx tbody tr.ob-mx-row');
    counts.cells = visCount('table.ob-mx td.ob-cell[data-svc]');
    counts.alert_rows = visCount('table.ob-al-tbl tbody tr.ob-al-row');
    counts.temp_rows = visCount('table.ob-temp-tbl tbody tr');
    primaryDrawn = counts.matrix_rows;
  }

  // 2. Horizontal scroll & elements wider than viewport
  const docScrollW = Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0);
  const clientW = document.documentElement.clientWidth || vpW;
  const hscroll = docScrollW > vpW + 1;
  const wider = [];
  const allEls = document.querySelectorAll('body *');
  for (const el of allEls) {
    if (!isVis(el)) continue;
    // Skip elements inside an intentionally horizontally scrollable container if the page itself doesn't overflow?
    // Wait: report anything whose bounding box visually extends past the viewport right edge.
    const r = el.getBoundingClientRect();
    if (r.right > vpW + 2) {
      // Check if clipped by an ancestor with overflow-x: auto|scroll|hidden
      let clipped = false;
      let p = el.parentElement;
      while (p && p !== document.body && p !== document.documentElement) {
        const pcs = getComputedStyle(p);
        if (pcs.overflowX === 'auto' || pcs.overflowX === 'scroll' || pcs.overflowX === 'hidden' || pcs.overflowX === 'clip') {
          const pr = p.getBoundingClientRect();
          if (pr.right <= vpW + 2) { clipped = true; break; }
        }
        p = p.parentElement;
      }
      if (!clipped) {
        wider.push({
          sel: descEl(el),
          right: Math.round(r.right),
          width: Math.round(r.width),
          text: (el.textContent || '').trim().slice(0, 48)
        });
        if (wider.length >= 15) break;
      }
    }
  }

  // 3. Text overflow (clipped/truncated visible leaf text elements)
  const textOverflows = [];
  let textOverflowTotal = 0;
  for (const el of allEls) {
    if (!isVis(el)) continue;
    const tag = el.tagName;
    if (tag === 'SVG' || tag === 'PATH' || tag === 'TABLE' || tag === 'TBODY' || tag === 'THEAD' || tag === 'TR' || tag === 'SELECT') continue;
    const cs = getComputedStyle(el);
    if (cs.overflowX !== 'hidden' && cs.overflowX !== 'clip' && cs.textOverflow !== 'ellipsis') continue;
    if (el.clientWidth <= 4) continue;
    if (el.scrollWidth > el.clientWidth + 2) {
      // Prefer leaf-ish elements with direct text
      const txt = (el.textContent || '').trim();
      if (!txt) continue;
      if (el.children.length > 3) continue;
      textOverflowTotal++;
      if (textOverflows.length < 10) {
        textOverflows.push({
          sel: descEl(el),
          scrollW: Math.round(el.scrollWidth),
          clientW: Math.round(el.clientWidth),
          text: txt.slice(0, 48)
        });
      }
    }
  }

  // 4. Check DOM for ESXi / vCenter nodes drawn as VM tiles across Services, Service Detail, and Ops Monitor
  const infraSet = new Set((infraNames || []).map(x => String(x).toLowerCase()));
  const infraShort = new Set((infraNames || []).map(x => String(x).toLowerCase().split('.')[0]));
  const domVmHits = [];
  if (viewId === 'services') {
    for (const tile of document.querySelectorAll('.svc-tile')) {
      const hasVmGlyph = !!tile.querySelector('circle.tile-glyph');
      if (!hasVmGlyph) continue;
      const lbl = (tile.getAttribute('aria-label') || tile.getAttribute('title') || tile.textContent || '').toLowerCase();
      for (const sn of infraShort) {
        if (sn && lbl.includes(sn)) {
          domVmHits.push({view: 'services', node: sn, label: lbl.slice(0, 80)});
        }
      }
    }
  } else if (viewId === 'service_detail') {
    for (const row of document.querySelectorAll('.svc-dt-row')) {
      if (!row.querySelector('.svcd-kind.is-vm')) continue;
      const nmEl = row.querySelector('.svcd-node-nm');
      const lbl = ((nmEl ? nmEl.textContent : row.textContent) || '').trim().toLowerCase();
      for (const sn of infraShort) {
        if (sn && (lbl === sn || lbl.startsWith(sn + '.'))) {
          domVmHits.push({view: 'service_detail', node: sn, label: lbl.slice(0, 80)});
        }
      }
    }
  } else if (viewId === 'monitor') {
    for (const tile of document.querySelectorAll('.fl-ntile')) {
      if (!tile.querySelector('.fl-nt-kind.is-vm')) continue;
      const nmEl = tile.querySelector('.fl-nt-nm');
      const lbl = ((nmEl ? nmEl.textContent : tile.textContent) || '').trim().toLowerCase();
      for (const sn of infraShort) {
        if (sn && lbl.includes(sn)) domVmHits.push({view: 'monitor', node: sn, label: lbl.slice(0, 80)});
      }
    }
  }

  // 5. Check visible text nodes starting with "svc_" outside the small "from SolarWinds group" tag on node tiles
  const rawSvcTextNodes = [];
  if (document.body) {
    const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let tn;
    while ((tn = tw.nextNode())) {
      const txt = (tn.nodeValue || '').trim();
      if (!txt || !/^svc_/i.test(txt)) continue;
      const pe = tn.parentElement;
      if (!pe || !isVis(pe)) continue;
      const tag = (pe.tagName || '').toUpperCase();
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') continue;
      if (pe.closest('[data-sw-group-tag], .fl-nt-src.is-sw, .svcd-src-tag.is-sw')) continue;
      rawSvcTextNodes.push({sel: descEl(pe), text: txt.slice(0, 64)});
      if (rawSvcTextNodes.length >= 25) break;
    }
  }

  return {
    counts,
    primary_drawn: primaryDrawn,
    site_order_dom: siteOrderDom,
    row_labels: rowLabels,
    doc_scroll_w: docScrollW,
    client_w: clientW,
    viewport_w: vpW,
    hscroll,
    wider_elements: wider,
    text_overflow_count: textOverflowTotal,
    text_overflow_samples: textOverflows,
    dom_infra_as_vm: domVmHits,
    raw_svc_text_nodes: rawSvcTextNodes,
    skin: document.documentElement.getAttribute('data-skin') || '',
    theme: document.documentElement.getAttribute('data-theme') || '',
  };
})"""


def check_api_infra_as_vm(base_url, fx):
    """Query real /portal/api/wall/fleet and /portal/api/wall/services to check if any ESXi/vCenter
    node is classified or emitted as a VM."""
    pcfg = fx["portal_config"]
    esxi_set = {x.lower().split(".")[0] for x in pcfg.get("esxi_nodes") or []}
    vc_set = {x.lower().split(".")[0] for x in pcfg.get("vcenter_nodes") or []}
    infra_kind = {}
    for x in esxi_set:
        infra_kind[x] = "esxi"
    for x in vc_set:
        infra_kind[x] = "vcenter"

    hits = []
    # Check /portal/api/wall/fleet
    with urllib.request.urlopen(base_url + "/portal/api/wall/fleet", timeout=20) as r:
        fleet = json.loads(r.read().decode("utf-8"))
    for row in fleet.get("nodes") or []:
        name = str(row[1] or "")
        short = name.lower().split(".")[0]
        if short in infra_kind:
            vcode = str(row[9] or "")
            host_idx = row[10]
            flags = str(row[12] or "")
            if vcode or host_idx != -1 or any(ch in flags for ch in ("n", "v", "a")):
                hits.append({
                    "api": "/api/wall/fleet",
                    "kind": infra_kind[short],
                    "name": name,
                    "vcenter_vm": vcode,
                    "host_idx": host_idx,
                    "flags": flags,
                    "model": (fleet.get("models") or [])[row[17]] if isinstance(row[17], int) and 0 <= row[17] < len(fleet.get("models") or []) else "",
                })

    # Check /portal/api/wall/services
    with urllib.request.urlopen(base_url + "/portal/api/wall/services", timeout=20) as r:
        svcs = json.loads(r.read().decode("utf-8"))
    all_nodes = [n for s in svcs.get("services") or [] for n in s.get("nodes") or []]
    all_nodes.extend((svcs.get("network") or {}).get("nodes") or [])
    seen_svc = set()
    for n in all_nodes:
        name = str(n.get("name") or "")
        short = name.lower().split(".")[0]
        if short in infra_kind and (n.get("is_vm") or n.get("vm")):
            k = (short, n.get("vm") or n.get("is_vm"))
            if k not in seen_svc:
                seen_svc.add(k)
                hits.append({
                    "api": "/api/wall/services",
                    "kind": infra_kind[short],
                    "name": name,
                    "vm": n.get("vm"),
                    "is_vm": n.get("is_vm"),
                    "model": n.get("model") or "",
                })

    svc_list = svcs.get("services") or []
    svc_summary = {
        "service_count": len(svc_list),
        "named_services": [s["name"] for s in svc_list if not str(s.get("name", "")).startswith("Unassigned (") and s.get("id") != "unknown"],
        "unassigned_services": [s["name"] for s in svc_list if str(s.get("name", "")).startswith("Unassigned (")],
        "named_nodes": sum(len(s.get("nodes") or []) for s in svc_list if not str(s.get("name", "")).startswith("Unassigned (") and s.get("id") != "unknown"),
        "unassigned_nodes": sum(len(s.get("nodes") or []) for s in svc_list if str(s.get("name", "")).startswith("Unassigned (")),
        "sw_group_nodes": sum(1 for n in all_nodes if n.get("source_kind") == "sw_group"),
        "site_order": svcs.get("site_order") or [],
    }
    return hits, fleet, svcs, svc_summary


def build_montage(shot_paths, labels, out_jpg):
    """Build a 2x2 labeled montage JPEG using ImageMagick (magick montage / montage)."""
    magick = shutil.which("magick")
    montage = shutil.which("montage")
    if not (magick or montage):
        return False
    cmd = ([magick, "montage"] if magick else [montage])
    for spath, lbl in zip(shot_paths, labels):
        cmd.extend(["-label", lbl, spath])
    cmd.extend([
        "-tile", "2x2",
        "-geometry", "640x400+8+8",
        "-background", "#1e2228",
        "-fill", "#e8ecf2",
        "-pointsize", "14",
        "-quality", "88",
        out_jpg,
    ])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return res.returncode == 0 and os.path.exists(out_jpg)


def format_shape_txt(report):
    lines = [
        "FIELD-148 PORTAL SHAPE REPORT",
        "=============================",
        "Fixture: 967 SW nodes (821 up, 18 down, 10 warn, 88 unmgd, 30 unk), 15 sites (xm01=40), "
        "100 svc_*, 15 long loc_*, 10 os_*, 25 MAPS-GUID, 5 odd, 6 ESXi, 2 vCenter, "
        "Interfaces HTTP 400, 1 vol 100%, vc1 current (600 VMs), vc2 STALE 25m, No ONTAP, 28 AD DCs (lag 15m), "
        "portal_site_map_coords (7 match + 1 unknown).",
        "",
    ]
    api_vm_hits = report.get("api_infra_as_vm") or []
    lines.append("ESXi/vCenter drawn or classified as VM (API): %d" % len(api_vm_hits))
    for h in api_vm_hits:
        lines.append("  - [%s] %s (%s): %s" % (h["api"], h["name"], h["kind"], json.dumps(h)))
    svc_sum = report.get("service_summary") or {}
    if svc_sum:
        lines.append(
            "Services resolved: named=%d (%d nodes) | unassigned=%d (%d nodes) | sw_group=%d nodes | site_order=%s"
            % (
                len(svc_sum.get("named_services") or []),
                svc_sum.get("named_nodes") or 0,
                len(svc_sum.get("unassigned_services") or []),
                svc_sum.get("unassigned_nodes") or 0,
                svc_sum.get("sw_group_nodes") or 0,
                svc_sum.get("site_order") or [],
            )
        )
    lines.append("")

    for v in report["views"]:
        lines.append("=== %s (%s) ===" % (v["label"], v["path"]))
        if v.get("montage"):
            lines.append("  Montage: %s" % v["montage"])
        for c in v["combos"]:
            tag = "%dx%d %s" % (c["w"], c["h"], c["theme"])
            cnt_s = ", ".join("%s=%s" % (k, val) for k, val in c["counts"].items())
            hscroll_s = "FAIL (scrollW=%d > %d; %d wider els)" % (c["doc_scroll_w"], c["viewport_w"], len(c["wider_elements"])) if c["hscroll"] else "ok (scrollW=%d <= %d)" % (c["doc_scroll_w"], c["viewport_w"])
            ov_s = "%d clipped" % c["text_overflow_count"]
            err_s = "%d errors" % len(c["console_errors"])
            lines.append("  [%s] drawn=%d (%s) | hscroll: %s | text-overflow: %s | console: %s" % (
                tag, c["primary_drawn"], cnt_s, hscroll_s, ov_s, err_s
            ))
            if c["wider_elements"]:
                for w in c["wider_elements"][:5]:
                    lines.append("      wider: %s right=%d w=%d %r" % (w["sel"], w["right"], w["width"], w["text"]))
            if c["text_overflow_samples"]:
                for ov in c["text_overflow_samples"][:4]:
                    lines.append("      overflow: %s (%d > %d) %r" % (ov["sel"], ov["scrollW"], ov["clientW"], ov["text"]))
            for err in c["console_errors"]:
                lines.append("      JS ERROR: %s" % err)
            for dh in c.get("dom_infra_as_vm") or []:
                lines.append("      DOM ESXi/vCenter AS VM: %s" % json.dumps(dh))
        lines.append("")
    return "\n".join(lines)


def run_harness(out_dir=DEFAULT_OUT, fixture_dir=FIXTURE_DIR, make_shots=True, shots_dir=None):
    browser = find_browser()
    if not browser:
        raise RuntimeError("No headless Chrome/Chromium found")
    os.makedirs(out_dir, exist_ok=True)
    raw_dir = os.path.join(out_dir, "raw")
    if make_shots:
        os.makedirs(raw_dir, exist_ok=True)
        if shots_dir:
            os.makedirs(shots_dir, exist_ok=True)

    base_url, stop, fx = start_field_portal(fixture_dir)
    pcfg = fx["portal_config"]
    infra_names = list(pcfg.get("esxi_nodes") or []) + list(pcfg.get("vcenter_nodes") or []) + \
                  list(pcfg.get("esxi_dns") or []) + list(pcfg.get("vcenter_dns") or [])

    shot_alias = {
        "lights": "lights",
        "monitor": "ops-monitor",
        "service_detail": "service-detail",
        "sitemap": "site-map",
    }

    cdp = CdpClient(browser, 1280, 800)
    try:
        api_vm_hits, _, _, svc_summary = check_api_infra_as_vm(base_url, fx)

        # Prime origin so we can set localStorage cleanly
        cdp.go(base_url + "/portal/wall?view=lights&freeze=1")

        view_reports = []
        for view in VIEWS:
            vid = view["id"]
            combos_out = []
            shot_paths = []
            shot_labels = []
            for w, h, theme in COMBOS:
                cdp.console_errors.clear()
                cdp.set_viewport(w, h)
                # Set theme in localStorage on this origin before navigating
                cdp.js(
                    "localStorage.setItem('site-report-theme', %s);"
                    "localStorage.removeItem('sa.ancc.view');"
                    "localStorage.removeItem('opsWall.style');" % json.dumps(theme)
                )
                cdp.go(base_url + view["path"])
                cdp.js("document.documentElement.setAttribute('data-theme', %s);" % json.dumps(theme))
                ready = cdp.wait_js(view["wait_js"], timeout=18)
                # Let layout + fonts + async redraws settle
                time.sleep(0.35)
                cdp.js("document.documentElement.setAttribute('data-theme', %s);" % json.dumps(theme))
                time.sleep(0.15)

                meas = cdp.js("(%s)(%s, %d, %s)" % (
                    MEASURE_JS, json.dumps(vid), w, json.dumps(infra_names)
                )) or {
                    "counts": {}, "primary_drawn": 0, "site_order_dom": [], "doc_scroll_w": 0, "client_w": w,
                    "viewport_w": w, "hscroll": False, "wider_elements": [],
                    "text_overflow_count": 0, "text_overflow_samples": [], "dom_infra_as_vm": [],
                }
                meas["w"] = w
                meas["h"] = h
                meas["theme"] = theme
                meas["ready"] = bool(ready)
                meas["console_errors"] = list(cdp.console_errors)

                if make_shots:
                    png_path = os.path.join(raw_dir, "%s-%dx%d-%s.png" % (vid, w, h, theme))
                    cdp.screenshot(png_path)
                    meas["screenshot"] = png_path
                    shot_paths.append(png_path)
                    shot_labels.append("%s · %dx%d · %s" % (view["label"], w, h, theme))
                    if shots_dir and w == 1280 and vid in shot_alias:
                        dst = os.path.join(shots_dir, "%s-1280-%s.png" % (shot_alias[vid], theme))
                        shutil.copy2(png_path, dst)

                combos_out.append(meas)

            montage_path = ""
            if make_shots and len(shot_paths) == 4:
                out_jpg = os.path.join(out_dir, "montage-%s.jpg" % vid)
                if build_montage(shot_paths, shot_labels, out_jpg):
                    montage_path = out_jpg

            view_reports.append({
                "id": vid,
                "label": view["label"],
                "path": view["path"],
                "expect_data": view["expect_data"],
                "montage": montage_path,
                "combos": combos_out,
            })

        report = {
            "generated_at": _iso(time.time()),
            "out_dir": out_dir,
            "api_infra_as_vm": api_vm_hits,
            "service_summary": svc_summary,
            "views": view_reports,
        }

        shape_txt = format_shape_txt(report)
        with open(os.path.join(out_dir, "SHAPE.txt"), "w", encoding="utf-8") as fh:
            fh.write(shape_txt)
        with open(os.path.join(out_dir, "SHAPE.json"), "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
            fh.write("\n")

        return report
    finally:
        cdp.close()
        stop()


def main():
    ap = argparse.ArgumentParser(description="Render real portal pages against the field_148 fixture.")
    ap.add_argument("--out", default=DEFAULT_OUT, help="Output directory for shots, montages, and SHAPE.txt")
    ap.add_argument("--no-shots", action="store_true", help="Skip PNG screenshots and JPEG montages")
    ap.add_argument("--shots-dir", default="", help="Optional directory to save 1280x800 light+dark shots for the 4 core pages")
    args = ap.parse_args()
    rep = run_harness(out_dir=args.out, make_shots=not args.no_shots, shots_dir=args.shots_dir or None)
    print(format_shape_txt(rep))


if __name__ == "__main__":
    main()
