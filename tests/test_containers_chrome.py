#!/usr/bin/env python3
"""Exercise the deployed page body, looks and flyout using the portal's Chrome harness."""
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_containers import FILES, containers_page, sample, sp
from render_field_148 import CdpClient, find_browser


class Browser(unittest.TestCase):
    def test_share_fields(self):
        script = (FILES / "static/containers.js").read_text()
        start = script.index("  function containerShareLines(")
        end = script.index("\n  }", start) + len("\n  }")
        output = subprocess.check_output(["node", "-e", script[start:end] + """
          const c = {owner:"root",state:"running",health:"healthy",env:["PASSWORD=secret"],log_preview:["log text"]};
          const ev = {Time:"06:00",Status:"start",Detail:"log text",HealthStatus:"secret"};
          console.log(JSON.stringify(containerShareLines("app01", c, [ev])));"""], text=True)
        self.assertEqual(json.loads(output), ["app01 / root", "State: running", "Health: healthy",
                                             "1 retained events", "06:00 · start"])

    def test_flyout(self):
        browser = find_browser()
        if not browser:
            self.skipTest("Chrome unavailable")
        reports = {owner: sample(owner) for owner in ("root", "ansible")}
        hosts, events = [], {}
        layouts = [
            [("very-long-container-name-for-the-site-portal-application","ansible","running","unhealthy"), ("proxy","root","running","healthy")],
            [("worker","ansible","restarting",None), ("queue","ansible","running","healthy")],
            [("archive","root","exited",None), ("metrics","root","running","healthy")],
        ]
        for i, layout in enumerate(layouts, 1):
            name = "server-long-name-01.cluster1.example.mil" if i == 1 else "app%02d" % i
            owners = sorted({row[1] for row in layout})
            host = dict(name=name, owners=[dict(owner=o, errors=[]) for o in owners], containers=[],
                        health=["unhealthy","restarting","stopped or inactive"][i-1],
                        cpu="%.1f%%" % (8.4*i), memory="%d GiB" % i, memory_bytes=16*1024**3,
                        read_at="2026-01-02T10:0%d:00Z" % i,
                        image_bytes=12*i*1024**3, volume_bytes=7*i*1024**3)
            host["pcp"] = {"mounts":{"time":120,"filesystems":{"/":{"used_kib":81,"capacity_kib":100}}}}
            host["sparks"] = {m:[[60,1],[120,2]] for m in ("cpu_total","used","physmem","cores")}
            for k in ("images","volumes"):
                host[k] = [dict(r, owner=o) for o in owners for r in reports[o][k]]
            image = "registry.corp.example.mil/site/ee-all:2"
            host["images"][0]["names"] = [image]
            host["volumes"][0]["name"] = "very-long-persistent-volume-name-for-the-site-portal-application"
            for j, (container, owner, state, health) in enumerate(layout):
                cid = "%064x" % (i*10+j)
                row = dict(reports[owner]["containers"][0], id=cid, name=container, image=image, owner=owner, state=state,
                           health=health, started="2026-01-01T10:00:00Z", restarts=j, command=["serve","+1 args"],
                           last_health="GET /ready returned HTTP 503" if health == "unhealthy" else "OK" if health else None,
                           mounts=[dict(Source="/srv/data", Destination="/data", RW=False)], ports={},
                           labels={"service":container})
                host["containers"].append(row)
                events[name,owner,cid] = [dict(Type="container", Time="2026-01-02T09:05:00Z", Status="start", Name=container),
                                          dict(Type="container", Time="2026-01-02T09:00:00Z", Status="create", Name=container)]
            hosts.append(host)
        doc = dict(read_at=hosts[-1]["read_at"], job=42, settings=dict(interval=5, images=50, volumes=25),
                   allowed=["podman_action", "act_triage"], hosts=hosts)
        body, head = containers_page.page("/portal/", {})
        cfg = sp.Config({"PORTAL_PATH": "/portal/"})
        html = sp.shell(cfg, "Containers", body, "Reader", token="fixture-token", page="containers", head=head).encode()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = self.path.partition("?")[0]
                data, kind = b"", "application/json"
                if path == "/portal/containers":
                    data, kind = html, "text/html"
                elif path == "/portal/api/containers":
                    query = parse_qs(urlsplit(self.path).query)
                    if "range" in query:
                        metrics = ("cpu","mem_usage","mem_limit") if query.get("instance") else (
                            "user","sys","wait","used","cached","available","physmem","cores","load","read_bytes","write_bytes","in.bytes","out.bytes")
                        data = json.dumps(dict(series={m:[[60,1],[120,2]] for m in metrics}, step=60)).encode()
                    elif "events" in query:
                        key = tuple(query[k][0] for k in ("host","owner","events"))
                        data = json.dumps({"events":events[key]}).encode()
                    else:
                        data = json.dumps(doc).encode()
                elif path.startswith("/portal/static/") and path.rsplit("/", 1)[-1] in (
                        "portal.js", "portal.css", "teams-share.css", "portal-looks.css", "containers.css", "containers.js", "ops-kit.js"):
                    data = (FILES / "static" / Path(path).name).read_bytes()
                    kind = "text/css" if path.endswith(".css") else "application/javascript"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        cdp = CdpClient(browser)
        self.addCleanup(cdp.close)
        cdp.go("http://127.0.0.1:%s/portal/containers" % server.server_port)
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-open]')"))
        from test_portal_145 import open_share
        open_share(self, cdp, "#containers > header .share-teams", "Fleet inventory")
        open_share(self, cdp, "#pc-host-detail .share-teams", hosts[0]["name"])
        cdp.js("document.querySelector('[data-open]').click()")
        self.assertTrue(cdp.wait_js("location.hash.startsWith('#container=') && document.querySelector('dialog').open"))
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelector('dialog[open]')?.innerText.includes('very-long-container-name-for-the-site-portal-application')"))
        def check_text():
            visible = cdp.js("document.body.innerText")
            self.assertNotIn("[]", visible)
            self.assertNotIn("{}", visible)
            self.assertTrue(all(int(n) <= 1440 for n in re.findall(r"(\d+) min ago", visible)))

        check_text()
        self.assertTrue(cdp.js("""document.querySelector('[data-action="start"]').disabled"""))
        self.assertIn("/srv/data -> /data (ro)", cdp.js("document.querySelector('dialog').innerText"))
        self.assertIn("Logs: run Logs to read them", cdp.js("document.querySelector('dialog').innerText"))
        cdp.js("""document.querySelector('[data-pane="Events"]').click()""")
        self.assertTrue(cdp.wait_js("document.querySelector('dialog tbody')?.innerText.includes('very-long-container-name-for-the-site-portal-application')"))
        plain = open_share(self, cdp, "#pc-fly .share-teams", layouts[0][0][0])
        self.assertIn("2026-01-02T09:05:00Z · start", plain)
        self.assertIn("Health: unhealthy", plain)
        self.assertIn("start", cdp.js("document.querySelector('dialog tbody tr').innerText"))
        cdp.js("""document.querySelector('[data-pane="Overview"]').click()""")
        cdp.js("""window.fixtureFetch = window.fetch;
                  window.confirm = text => { window.fixtureQuestion = text; return true };
                  window.fetch = async (url, opts) => {
                    if (url.endsWith("/api/jobs/123")) return {ok:true, json:async () => ({status:"successful",artifacts:{podman_result:"poll finished"}})};
                    if (!opts?.body) return window.fixtureFetch(url, opts);
                    window.fixtureAction = JSON.parse(opts.body).vars;
                    return {json:async () => ({job_id:123})};
                  };
                  document.querySelector('dialog [data-action=logs]').click()""")
        self.assertTrue(cdp.wait_js("window.fixtureAction?.podman_action === 'logs'"))
        self.assertFalse(cdp.js("!!document.querySelector('#pc-fly .share-teams')"))
        self.assertEqual(cdp.js("window.fixtureAction.podman_lines"), "100")
        self.assertIn("Runs AAP job 'Podman - container action' on server-long-name-01.cluster1.example.mil as ansible", cdp.js("window.fixtureQuestion"))
        cdp.js("""window.edited = document.getElementById("pc-lines"); edited.focus(); edited.value = "243";
                  edited.dispatchEvent(new Event("input",{bubbles:true}));
                  document.querySelector(".pc-filters").dispatchEvent(new Event("input"))""")
        self.assertTrue(cdp.wait_js("document.querySelector('dialog').innerText.includes('poll finished')"))
        self.assertTrue(cdp.js("document.activeElement === edited && edited.value === '243'"))
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelector('dialog[open]')?.innerText.includes('Logs: run Logs to read them')"))
        check = "Array.from(document.querySelectorAll('html,#containers,dialog,table,td,.pc-panel,.pc-charts,.pc-chart')).every(n=>!n.clientWidth || n.scrollWidth<=n.clientWidth+1)"
        def check_layout():
            self.assertTrue(cdp.js(check))
            self.assertEqual(cdp.js("""Array.from(document.querySelectorAll('#containers td button')).filter(b => {
                const cell = b.closest('td'), next = cell.nextElementSibling;
                const box = b.getBoundingClientRect();
                if (box.right > cell.getBoundingClientRect().right + 1) return true;
                if (!next) return false;
                const range = document.createRange();
                range.selectNodeContents(next);
                return [...range.getClientRects()].some(r => box.right > r.left && box.left < r.right &&
                    box.top < r.bottom && box.bottom > r.top);
            }).map(b => b.textContent)"""), [])

        for width in (1280,800):
            cdp.set_viewport(width, 900)
            for theme in ("light","dark"):
                for skin in ("atlas","contour-lite","metro-atlas","metro-calm","metro-wall","metro","atlas-clean","atlas-night","strata"):
                    cdp.js("Object.assign(document.documentElement.dataset," + json.dumps(dict(theme=theme,skin=skin)) + ")")
                    check_layout()
                cdp.js("document.documentElement.dataset.skin='metro-atlas'")
                open_share(self, cdp, "#pc-fly .share-teams", layouts[0][0][0])
                shots = os.environ.get("CONTAINERS_SHOTS")
                if shots:
                    out = Path(shots) if shots not in ("1","true") else Path.home() / "relpub/build-16220/shots"
                    out.mkdir(parents=True, exist_ok=True)
                    cdp.screenshot(str(out / ("container-%d-%s.png" % (width,theme))))
                cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
                self.assertTrue(cdp.wait_js("!document.querySelector('dialog').open && !location.hash"))
                check_text()
                for tab in ("Images", "Volumes", "Performance", "Containers"):
                    cdp.js("document.querySelector('[data-tab=" + tab + "]').click()")
                    if tab == "Performance":
                        for span in ("24h","7d","1h"):
                            cdp.js("document.querySelector('[data-range=\""+span+"\"]').click()")
                            self.assertTrue(cdp.wait_js("!!document.querySelector('#pc-host-detail .pc-chart svg')"))
                            check_layout()
                        for skin in ("atlas","contour-lite","metro-atlas","metro-calm","metro-wall","metro","atlas-clean","atlas-night","strata"):
                            cdp.js("document.documentElement.dataset.skin="+json.dumps(skin))
                            check_layout()
                    check_layout()
                self.assertTrue(cdp.js("!!document.querySelector('#pc-fleet .pc-spark svg')"))
                cdp.js("document.querySelectorAll('[data-open]')[1].click()")
                self.assertTrue(cdp.wait_js("!!document.querySelector('dialog .pc-spark svg')"))
                cdp.js("document.querySelector('dialog [data-close]').click()")
                if shots:
                    cdp.screenshot(str(out / ("fleet-%d-%s.png" % (width,theme))))
                cdp.js("document.querySelector('[data-open]').click()")


if __name__ == "__main__":
    unittest.main()
