#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.149.4: Tests for Linux software inventory per-host installed package browser (Variant B)
on the report website:
- Compact per-host TSV embedded lazily (no inline <tr> package rows, compact page weight)
- Changed-first ordering (New, Updated with 'was <old>', Removed struck through, then unchanged)
- Per-host cap via sw_inventory_web_max_packages (default 5000; above it 'First N shown - full list in the CSV')
- Hosted per-host CSV link beside the page (web only; email unchanged; top Files list uncluttered)
- Hostile package name / version escaping (XSS & TSV-injection safe; DOM-only / Trusted Types safe)
- All four server-view report looks (atlas, brief, ops, glass)
- Headless Chrome interactive + zero side-scroll gate at 1280 and 800 px in light and dark
  (using the tests/test_no_side_scroll.py CHECK_JS pattern).
Placeholders only: SITEA, corp.example.mil, 192.0.2.x.
"""
import csv
import hashlib
import importlib.util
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
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [
    os.path.join(ROOT, "plugins", "module_utils"),
    os.path.join(ROOT, "plugins", "filter"),
    HERE,
]

import ansible.module_utils  # noqa: E402
import site_sw_inventory as sw  # noqa: E402
import site_report_files as rf  # noqa: E402
import site_time as stime  # noqa: E402
import site_banner as sban  # noqa: E402
import site_report_page as srp  # noqa: E402
import site_portal_looks as spl  # noqa: E402
import site_festive as sfest  # noqa: E402
import server_view_filters as svf  # noqa: E402
import site_filters as sf  # noqa: E402

for _n, _m in (
    ("site_sw_inventory", sw),
    ("site_report_files", rf),
    ("site_time", stime),
    ("site_banner", sban),
    ("site_report_page", srp),
    ("site_portal_looks", spl),
    ("site_festive", sfest),
):
    sys.modules["ansible.module_utils." + _n] = _m
    setattr(ansible.module_utils, _n, _m)


def _load_mod(name, rel_path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel_path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


sw_mod = _load_mod("site_sw_inventory_mod_1494", os.path.join("roles", "sw_inventory", "library", "site_sw_inventory.py"))
web_mod = _load_mod("site_report_web_mod_1494", os.path.join("roles", "site_email", "library", "site_report_web.py"))

S = sw.SEP


def _rpm_row(name, epoch, version, release, arch="x86_64", vendor="Red Hat, Inc.", ts="1764036131", src=None):
    src = src if src is not None else "%s-%s-%s.src.rpm" % (name, version, release)
    return S.join([name, epoch, epoch if epoch != "(none)" else "0", version, release, arch, vendor, str(ts), src])


def _read_text(rows, os_id="rhel", ver="9.4", kernel="5.14.0-427.42.1.el9_4.x86_64", at="2026-12-02T06:00:00Z"):
    lines = [
        "@@sw-read 1", "@@read_at " + at, "@@os_id " + os_id, "@@version_id " + ver,
        "@@pretty Red Hat Enterprise Linux " + ver, "@@kernel " + kernel, "@@rpm",
    ]
    lines += list(rows) + ["@@repo_rc 0 none", "@@end"]
    return "\n".join(lines) + "\n"


def _jinja_env():
    import jinja2
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(os.path.join(ROOT, "roles", "site_email", "templates")),
        autoescape=False,
    )
    env.filters.update(
        report_cell_html=sf.report_cell_html,
        report_hidden_columns=sf.report_hidden_columns,
        report_sparkline=sf.report_sparkline,
        report_runway_bar=sf.report_runway_bar,
        report_cards_html=sf.report_cards_html,
        report_rule_texts_html=sf.report_rule_texts_html,
        safe_link=sf.safe_link,
        safe_ref=sf.safe_ref,
        safe_site_url=sf.safe_site_url,
        safe_data=sf.safe_data,
        report_tidy=sf.report_tidy,
        report_head=sf.report_head,
    )
    return env


def _render_look(look, report, **extra):
    tpl = "report_%s.html.j2" % look
    ctx = {
        "_report": report,
        "_page_report": report,
        "_email_footer": "AAP job 48210 (Linux - software inventory)",
        "_page_logo_cid": "",
        "_page_template": "Linux - software inventory",
        "_page_runs": [],
        "report_email_header_text": "Site automation report",
        "report_servers_view": True,
    }
    ctx.update(extra)
    return _jinja_env().get_template(tpl).render(**ctx)


def _run_sw_inventory(work, out_dir, host_reads, baseline_hosts=None, not_read=None, web_max=5000, web_server_view=True):
    os.makedirs(out_dir, exist_ok=True)
    if baseline_hosts:
        state = {"format": "sw-inventory-state/1", "hosts": baseline_hosts}
        with open(os.path.join(out_dir, sw_mod.STATE), "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    hosts_arg = []
    for h, txt in host_reads.items():
        with open(os.path.join(work, sw_mod.read_name(h)), "w", encoding="utf-8") as fh:
            fh.write(txt)
        hosts_arg.append({"host": h, "reason": "", "skipped": False})
    for h, reason in (not_read or {}).items():
        hosts_arg.append({"host": h, "reason": reason, "skipped": False})
    params = {
        "work_dir": work,
        "hosts": hosts_arg,
        "read_at": "2026-12-02T06:00:00Z",
        "job": 48210,
        "outputs": ["shield", "csv", "json"],
        "dir": out_dir,
        "shield_subdir": "shield",
        "share": "",
        "share_subdir": "",
        "share_refused": False,
        "share_auth": "negotiate",
        "share_encrypt": False,
        "share_port": 445,
        "shares": [],
        "shares_error": "",
        "keep_days": 90,
        "xlsx_max_rows": 20000,
        "web_max_packages": web_max,
        "web_server_view": web_server_view,
        "email_max_mb": 10.0,
        "top": 15,
    }
    return sw_mod.run(params)


def _server_view_input(res):
    with open(res["server_view_file"], encoding="utf-8") as fh:
        return json.load(fh)


def _publish_local(site_dir, rel_page, html, downloads, look="atlas"):
    """Publish a rendered report page + external site-report.*.js + hosted files into site_dir."""
    os.makedirs(site_dir, exist_ok=True)
    hosted, refused = rf.prepare(downloads, 20, list(rf.TYPES) + [".json"])
    folder = rf.folder_of(rel_page)
    fdir = os.path.join(site_dir, folder)
    if hosted:
        os.makedirs(fdir, exist_ok=True)
        for f in hosted:
            with open(os.path.join(fdir, f["name"]), "wb") as fh:
                fh.write(rf.read_bytes(f))
    js = web_mod.page_script(html)
    js_name = web_mod.page_script_name(html)
    h = web_mod.web_page(html, [], look)
    h = rf.put_files(h, hosted, refused, rel_page, folder, True)
    h = web_mod.deferred_page(h, rel_page, js, js_name)
    if js and js_name == web_mod.SCRIPT:
        js_file = web_mod.report_script_file(js)
        with open(os.path.join(site_dir, js_file), "w", encoding="utf-8") as fh:
            fh.write(js)
    page_path = os.path.join(site_dir, rel_page)
    os.makedirs(os.path.dirname(page_path), exist_ok=True)
    with open(page_path, "w", encoding="utf-8") as fh:
        fh.write(h)
    return page_path, h, hosted, refused


# Same horizontal-overflow + clipped-box check as tests/test_no_side_scroll.py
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
    if (el.closest('[aria-hidden="true"], .sr-only, .vh')) return false;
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
        offenders.push({kind: 'overflow-' + ox, sel: desc(el), scrollW: Math.round(el.scrollWidth), clientW: Math.round(el.clientWidth), overflowX: ox, text: (el.textContent || '').trim().slice(0, 60)});
      } else if ((ox === 'hidden' || ox === 'clip') && cs.textOverflow !== 'ellipsis') {
        if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA') continue;
        // Skip report_atlas decorative .hero::after radial glow orb (intentionally positioned right:-120px inside overflow:hidden)
        if (el.tagName === 'HEADER' && el.classList.contains('hero')) continue;
        offenders.push({kind: 'clipped', sel: desc(el), scrollW: Math.round(el.scrollWidth), clientW: Math.round(el.clientWidth), overflowX: ox, text: (el.textContent || '').trim().slice(0, 60)});
      } else if (ox === 'visible' && el !== docEl && el !== body) {
        if (['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON', 'SPAN', 'TD', 'TH'].includes(el.tagName)) {
          if (el.getBoundingClientRect().right <= vpW + 1.5) continue;
        }
        offenders.push({kind: 'overflow-visible', sel: desc(el), scrollW: Math.round(el.scrollWidth), clientW: Math.round(el.clientWidth), overflowX: ox, text: (el.textContent || '').trim().slice(0, 60)});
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
        offenders.push({kind: 'past-viewport', sel: desc(el), scrollW: Math.round(r.right), clientW: vpW, overflowX: ox, text: (el.textContent || '').trim().slice(0, 60)});
      }
    }
    if (offenders.length >= 25) break;
  }
  return {docDiff, offenders};
})"""


class SwInventoryPkgListUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-swpkg-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_default_setting_is_5000(self):
        with open(os.path.join(ROOT, "roles", "sw_inventory", "defaults", "main.yml"), "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertRegex(text, r"(?m)^sw_inventory_web_max_packages:\s*5000\b")
        self.assertEqual(sw.WEB_MAX_PACKAGES, 5000)

    def test_result_only_passes_package_tsv_file_path(self):
        res = _run_sw_inventory(self.tmp, os.path.join(self.tmp, "out"),
                                {"app01": _read_text([_rpm_row("pkg-test", "(none)", "2.0", "1.el9")])})
        sw_mod.result_put(self.tmp, res)
        result = sw_mod.result_take(self.tmp)
        self.assertNotIn('"tsv"', json.dumps(result))
        sec = svf.sw_inventory_server_view(_server_view_input(result))
        self.assertIn("pkg-test\t2.0-1.el9", sec["pkg_tsv"])

    def test_server_view_off_skips_per_host_csvs(self):
        res = _run_sw_inventory(self.tmp, os.path.join(self.tmp, "out"),
                                {"app01": _read_text([_rpm_row("pkg-test", "(none)", "2.0", "1.el9")])},
                                web_server_view=False)
        self.assertNotIn("server_view_file", res)
        self.assertEqual(res["web_host_files"], [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "host-csv")))
        self.assertTrue(res["web_files"])

    def test_per_host_csv_write_failure_is_shown_in_panel(self):
        write = sw_mod.LocalFolder.write

        def fail_host_csv(folder, rel, body):
            if rel.startswith("host-csv/"):
                raise sw_mod.Fail("SA-SWI-31", "test: cannot write host CSV", "")
            return write(folder, rel, body)

        reads = {"app01": _read_text([_rpm_row("pkg-%d" % i, "(none)", "2.0", "1.el9") for i in range(2)])}
        with patch.object(sw_mod.LocalFolder, "write", fail_host_csv):
            result = _run_sw_inventory(self.tmp, os.path.join(self.tmp, "out"), reads, web_max=1)
        self.assertEqual(result["web_host_files"], [])
        sec = svf.sw_inventory_server_view(_server_view_input(result))
        html = _render_look("atlas", dict(result["report"], sections=[sec]))
        self.assertIn("First 1 shown - this host's CSV is missing", html)
        self.assertNotIn("First 1 shown - full list in the CSV", html)

    def test_embedded_tsv_changed_first_order_and_email_unchanged(self):
        work = os.path.join(self.tmp, "work")
        out_dir = os.path.join(self.tmp, "out")
        os.makedirs(work, exist_ok=True)
        h1 = "lnx01.corp.example.mil"
        h2 = "lnx02.corp.example.mil"
        baseline = {
            h1: {
                "read_at": "2026-12-01T06:00:00Z",
                "packages": [
                    ["bash", "0", "5.1.8", "9.el9", "x86_64"],
                    ["openssl", "1", "3.0.7", "27.el9_4", "x86_64"],
                    ["openssl-devel", "1", "3.0.7", "27.el9_4", "x86_64"],
                    ["zlib", "0", "1.2.11", "40.el9", "x86_64"],
                ],
            },
            h2: {
                "read_at": "2026-12-01T06:00:00Z",
                "packages": [
                    ["bash", "0", "5.1.8", "9.el9", "x86_64"],
                    ["zlib", "0", "1.2.11", "40.el9", "x86_64"],
                ],
            },
        }
        reads = {
            h1: _read_text([
                _rpm_row("bash", "(none)", "5.1.8", "9.el9", ts=1744416000),
                _rpm_row("jq", "(none)", "1.6", "16.el9", ts=1796083200),
                _rpm_row("openssl", "1", "3.0.7", "28.el9_4", ts=1796083200),
                _rpm_row("zlib", "(none)", "1.2.11", "40.el9", ts=1744416000),
            ]),
            h2: _read_text([
                _rpm_row("bash", "(none)", "5.1.8", "9.el9", ts=1744416000),
                _rpm_row("zlib", "(none)", "1.2.11", "40.el9", ts=1744416000),
            ]),
        }
        res = _run_sw_inventory(work, out_dir, reads, baseline_hosts=baseline, not_read={"lnx03.corp.example.mil": "NOT REACHED - SSH timed out"})
        # Email attachments remain unchanged (only run CSV, JSON, shield zip - no per-host CSVs)
        att_names = [a["filename"] for a in res["attachments"]]
        self.assertFalse(any("-packages-" in n for n in att_names), att_names)
        # Per-host web CSVs live in web_host_files with inline_only=True
        host_csvs = {f["filename"]: f for f in res["web_host_files"]}
        self.assertIn("lnx01-packages-2026-12-02.csv", host_csvs)
        self.assertIn("lnx02-packages-2026-12-02.csv", host_csvs)
        self.assertTrue(all(f.get("inline_only") for f in host_csvs.values()))

        sec = svf.sw_inventory_server_view(_server_view_input(res))
        self.assertTrue(sec["server_view"])
        self.assertEqual(len(sec["tiles"]), 4)  # At a glance unchanged
        by = {s["host"]: s for s in sec["servers"]}
        # Unchanged host is now expandable because it has a package panel
        self.assertTrue(by[h2]["expandable"])
        self.assertIn("pkg_panel", by[h1])
        self.assertIn("pkg_panel", by[h2])
        self.assertNotIn("pkg_panel", by["lnx03.corp.example.mil"])
        # Existing changes expander (findings) unchanged
        self.assertEqual(len(by[h1]["findings"]), 3)

        # Verify changed-first order in embedded TSV for lnx01: new -> upd -> rem -> unchanged
        tsv = sec["pkg_tsv"]
        lines = tsv.splitlines()
        h1_idx = lines.index("#" + h1)
        h2_idx = lines.index("#" + h2)
        h1_rows = [ln.split("\t") for ln in lines[h1_idx + 1:h2_idx]]
        self.assertEqual([r[0] for r in h1_rows], ["jq", "openssl", "openssl-devel", "bash", "zlib"])
        self.assertEqual(h1_rows[0][4], "new")
        self.assertEqual((h1_rows[1][4], h1_rows[1][5]), ("upd", "1:3.0.7-27.el9_4"))
        self.assertEqual(h1_rows[2][4], "rem")
        self.assertEqual(len(h1_rows[3]), 4)  # unchanged omits chg/old columns

        # Render across all 4 looks: lazy (empty tbody), CSV link, brief <= 34px
        report = dict(res["report"], sections=[sec] + list(res["report"]["sections"]))
        for look in ("atlas", "brief", "ops", "glass"):
            html = _render_look(look, report)
            self.assertIn('<script type="text/plain" class="sw-pkg-data">', html, look)
            self.assertIn('<tbody data-pkg-body></tbody>', html, look)
            self.assertIn('href="site-report-file:lnx01-packages-2026-12-02.csv"', html, look)
            self.assertIn("Download this host's CSV", html, look)
            if look == "brief":
                style = html.split("<style>", 1)[1].split("</style>", 1)[0]
                sizes = re.findall(r"font-size:clamp\([^;]*?,\s*([\d.]+)(rem|px)\)", style) + re.findall(r"font-size:([\d.]+)(rem|px)", style)
                for v, unit in sizes:
                    self.assertLessEqual(float(v) * (16 if unit == "rem" else 1), 34, (v, unit))

    def test_cap_prioritizes_changes_and_full_list_in_csv(self):
        work = os.path.join(self.tmp, "work")
        out_dir = os.path.join(self.tmp, "out")
        os.makedirs(work, exist_ok=True)
        h1 = "lnx01.corp.example.mil"
        base_pkgs = [["pkg-%03d" % i, "0", "1.0", "1.el9", "x86_64"] for i in range(12)]
        cur_rows = [_rpm_row("pkg-%03d" % i, "(none)", "1.0", "1.el9") for i in range(12)]
        cur_rows.append(_rpm_row("zzz-added-pkg", "(none)", "2.0", "1.el9"))
        res = _run_sw_inventory(
            work, out_dir, {h1: _read_text(cur_rows)},
            baseline_hosts={h1: {"read_at": "2026-12-01T06:00:00Z", "packages": base_pkgs}},
            web_max=5,
        )
        sec = svf.sw_inventory_server_view(_server_view_input(res), {"max_packages": 5})
        pp = sec["servers"][0]["pkg_panel"]
        self.assertTrue(pp["capped"])
        self.assertEqual(pp["limit"], 5)
        self.assertEqual(pp["shown"], 5)
        self.assertEqual(pp["installed"], 13)
        # First row in TSV is the added package even though alphabetically last!
        p_lines = [ln.split("\t") for ln in sec["pkg_tsv"].splitlines() if ln and not ln.startswith("#")]
        self.assertEqual(len(p_lines), 5)
        self.assertEqual((p_lines[0][0], p_lines[0][4]), ("zzz-added-pkg", "new"))

        report = dict(res["report"], sections=[sec] + list(res["report"]["sections"]))
        html = _render_look("atlas", report)
        self.assertIn("First 5 shown - full list in the CSV", html)

        # Hosted per-host CSV contains ALL 13 packages (uncapped!)
        csv_path = res["web_host_files"][0]["path"]
        with open(csv_path, "r", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(len(rows) - 1, 13)
        self.assertEqual(rows[1][4], "zzz-added-pkg")
        self.assertEqual(rows[1][13], "added")

        # Cap = 0 embeds all packages
        res_all = _run_sw_inventory(
            work, out_dir, {h1: _read_text(cur_rows)},
            baseline_hosts={h1: {"read_at": "2026-12-01T06:00:00Z", "packages": base_pkgs}},
            web_max=0,
        )
        sec_all = svf.sw_inventory_server_view(_server_view_input(res_all), {"max_packages": 0})
        self.assertFalse(sec_all["servers"][0]["pkg_panel"]["capped"])
        self.assertEqual(sec_all["servers"][0]["pkg_panel"]["shown"], 13)

    def test_csv_hosting_inline_only_and_collision_and_formula_safety(self):
        work = os.path.join(self.tmp, "work")
        out_dir = os.path.join(self.tmp, "out")
        site_dir = os.path.join(self.tmp, "site")
        os.makedirs(work, exist_ok=True)
        # Two hosts with identical short name + Excel formula-like package name
        reads = {
            "app01.sitea.corp.example.mil": _read_text([
                _rpm_row("=cmd-pkg", "(none)", "1.0", "1.el9"),
                _rpm_row("bash", "(none)", "5.1.8", "9.el9"),
            ]),
            "app01.siteb.corp.example.mil": _read_text([
                _rpm_row("bash", "(none)", "5.1.8", "9.el9"),
            ]),
        }
        res = _run_sw_inventory(work, out_dir, reads)
        fnames = [f["filename"] for f in res["web_host_files"]]
        self.assertEqual(len(set(n.lower() for n in fnames)), 2, fnames)

        sec = svf.sw_inventory_server_view(_server_view_input(res))
        report = dict(res["report"], sections=[sec] + list(res["report"]["sections"]))
        raw_html = _render_look("atlas", report)
        downloads = res["web_files"] + res["web_host_files"]
        _path, pub_html, hosted, refused = _publish_local(site_dir, "sw/latest.html", raw_html, downloads)
        self.assertEqual(refused, [])
        # Top Files card shows only run-level CSV + JSON, NOT per-host CSVs
        sfiles_m = re.search(r'<section class="card sfiles".*?</section>', pub_html, re.S)
        self.assertIsNotNone(sfiles_m)
        self.assertIn("sw-inventory-", sfiles_m.group(0))
        for fn in fnames:
            self.assertNotIn(fn, sfiles_m.group(0))
            self.assertIn('href="latest-files/%s"' % fn, pub_html)
            self.assertTrue(os.path.isfile(os.path.join(site_dir, "sw", "latest-files", fn)))
        # Formula neutralized in per-host CSV
        with open(os.path.join(site_dir, "sw", "latest-files", fnames[0]), "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("'=cmd-pkg", text)

    def test_escaping_of_hostile_package_names(self):
        host = "lnx01.corp.example.mil"
        evil_name = 'evil</script><img src=x onerror=alert(1)>&"foo\tbar'
        evil_ver = "1.0</ScRiPt><b>x</b>"
        sec = svf.sw_inventory_server_view({
            "hosts": [{
                "host": host,
                "os": "rhel 9.4",
                "kernel": "5.14.0",
                "package_list": [
                    {"name": evil_name, "version": evil_ver, "release": "1.el9", "arch": "x86_64", "installed_at": "2026-12-01T00:00:00Z"},
                    {"name": "#hashpkg", "version": "1.0", "release": "1.el9", "arch": "noarch", "installed_at": "2026-12-01T00:00:00Z"},
                ],
                "csv_file": "lnx01-packages-2026-12-02.csv",
            }],
            "changes_by_host": {
                host: [{"change": "updated", "name": evil_name, "arch": "x86_64",
                        "old_evr": "0.9</script><svg onload=alert(2)>", "new_evr": evil_ver + "-1.el9"}],
            },
            "read_at": "2026-12-02T06:00:00Z",
        })
        html = _render_look("atlas", {"title": "Linux software inventory", "status": "ok", "sections": [sec]})
        # No raw </script> or <img> tag leaked inside <script type="text/plain" class="sw-pkg-data">
        tsv_block = html.split('<script type="text/plain" class="sw-pkg-data">', 1)[1].split("</script>", 1)[0]
        self.assertNotIn("<", tsv_block)
        self.assertNotIn(">", tsv_block)
        self.assertIn("\\x3c/script\\x3e", tsv_block)
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<svg onload=", html)

    def test_stored_package_tsv_is_escaped_at_render_time(self):
        sec = svf.sw_inventory_server_view({"hosts": [{"host": "app01", "packages": 1}]})
        sec["pkg_tsv"] = "#app01\npackage</script><!--marker\t1.0\tnoarch\t"
        doc = {"files": {"page": "sw/run.html"}, "data": {"report": {"title": "Inventory", "sections": [sec]}}, "entry": {}}
        report = srp.unpack(srp.pack(doc, 256 * 1024)[0])["data"]["report"]
        html = _render_look("atlas", report)
        self.assertIn('package<\\/script><\\!--marker\t1.0\tnoarch\t</script>', html)
        self.assertNotIn("package</script>", html)

    def test_copy_budget_keeps_fleet_page_and_changed_packages(self):
        from test_report_web import run_module, web_args

        hosts, changes = [], {}
        for i in range(64):
            name = "app%02d" % i
            packages = [{"name": "pkg-" + hashlib.sha256(("%d/%d" % (i, j)).encode()).hexdigest()[:20],
                         "version": "2.0", "release": "1.el9", "arch": "noarch"} for j in range(1499)]
            packages.append({"name": "zzz-changed", "version": "2.0", "release": "1.el9", "arch": "noarch"})
            hosts.append({"host": name, "package_list": packages, "csv_file": name + ".csv"})
            changes[name] = [{"change": "added", "name": "zzz-changed", "arch": "noarch", "new_evr": "2.0-1.el9"}]
        sec = svf.sw_inventory_server_view({"hosts": hosts, "changes_by_host": changes})
        report = {"title": "Inventory", "status": "ok", "sections": [sec]}
        args = web_args(self.tmp, page="sw/run.html", key="sw/latest.html", data={"report": report})
        budget = 256 * 1024
        self.assertGreater(len(srp._text(args["data"])), budget)
        csv_path = Path(self.tmp) / "app00.csv"
        csv_path.write_text("Package\nzzz-changed\n", encoding="utf-8")
        result = run_module(dict(args, keep=True, max_kb=256,
                                 downloads=[{"path": str(csv_path), "inline_only": True}]))
        packed, cut = result["packed"], result["cut"]
        self.assertLessEqual(len(packed), budget)
        self.assertEqual(cut[0][2], 64 * 1500)
        doc = srp.unpack(packed)
        report = doc["data"]["report"]
        kept = report["sections"][0]
        self.assertEqual(len(kept["servers"]), 64)
        self.assertEqual(kept["pkg_tsv"].count("\nzzz-changed\t"), 64)
        shown = kept["servers"][0]["pkg_panel"]["shown"]
        self.assertTrue(0 < shown < 1500)
        copied = run_module(dict(args, data=doc["data"], kept_files=doc["downloads"],
                                 downloads_refused=doc["downloads_refused"], theme="atlas",
                                 html=_render_look("atlas", report)))
        self.assertTrue(copied["published"], copied.get("error"))
        html = (Path(self.tmp) / "sw" / "run.html").read_text(encoding="utf-8")
        self.assertIn("First %d shown - full list in the CSV" % shown, html)
        self.assertIn("First %d shown - this host's CSV is missing" % shown, html)

    def test_page_weight_6x1500_stays_compact(self):
        work = os.path.join(self.tmp, "work")
        out_dir = os.path.join(self.tmp, "out")
        os.makedirs(work, exist_ok=True)
        reads = {}
        for hi in range(1, 7):
            rows = [
                _rpm_row("pkg-component-%04d" % pi, "(none)", "2.%d.1" % (pi % 20), "%d.el9_4" % (pi % 15),
                         arch="noarch" if pi % 5 == 0 else "x86_64", ts=1744416000 + (pi % 300) * 86400)
                for pi in range(1500)
            ]
            reads["lnx%02d.corp.example.mil" % hi] = _read_text(rows)
        res = _run_sw_inventory(work, out_dir, reads)
        sec = svf.sw_inventory_server_view(_server_view_input(res))
        report = dict(res["report"], sections=[sec] + list(res["report"]["sections"]))
        html_with = _render_look("atlas", report)
        # Baseline report without embedded package TSV (counts only) to measure exact weight added by 6x1500 packages
        sec_plain = svf.sw_inventory_server_view({
            "hosts": [{"host": h["host"], "os": h["os"], "kernel": h["kernel"], "read_at": h["read_at"], "packages": h["packages"]}
                      for h in _server_view_input(res)["hosts"]],
            "not_read": [], "skipped": [], "changes_by_host": {}, "first_seen": [], "read_at": res["read_at"],
        })
        html_plain = _render_look("atlas", dict(res["report"], sections=[sec_plain] + list(res["report"]["sections"])))
        added_bytes = len(html_with.encode("utf-8")) - len(html_plain.encode("utf-8"))
        # Compact TSV + lazy panel chrome for 6x1500 stays near the mockup's ~500 KB (vs ~2.5 MB for inline <tr>)
        self.assertLess(len(sec["pkg_tsv"].encode("utf-8")), 500 * 1024)
        self.assertLess(added_bytes, 520 * 1024, "Added package data too large: %d bytes" % added_bytes)


class SwInventoryPkgListBrowserTests(unittest.TestCase):
    def test_bulk_open_named_hosts_and_rpm_sort(self):
        import render_field_148 as r148
        browser = r148.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        versions = [("10.0", "1"), ("2.0", "10"), ("2.0", "2")]
        hosts = [{"host": host, "package_list": [
            {"name": "pkg-%d" % i, "version": version, "release": release, "arch": "noarch"}
            for i, (version, release) in enumerate(versions)]} for host in ("constructor", "__proto__")]
        sec = svf.sw_inventory_server_view({"hosts": hosts})
        html = _render_look("atlas", {"title": "Inventory", "status": "ok", "sections": [sec]})
        with tempfile.TemporaryDirectory() as tmp:
            page, _, _, _ = _publish_local(tmp, "run.html", html, [])
            cdp = r148.CdpClient(browser, width=1280, height=900)
            self.addCleanup(cdp.close)
            cdp.go(Path(page).as_uri())
            self.assertTrue(cdp.wait_js("!!window.siteReportServers && !document.querySelector('.srv-exp').hidden"))
            with self.subTest("Expand all leaves package tables empty"):
                cdp.js("document.querySelector('.srv-exp').click()")
                self.assertTrue(cdp.wait_js("document.querySelectorAll('tr.is-open').length === 2"))
                self.assertEqual(cdp.js("document.querySelectorAll('[data-pkg-body] tr').length"), 0)
            with self.subTest("Host lookups accept constructor and __proto__"):
                for host in ("constructor", "__proto__"):
                    cue = ".srv-tbl tr[data-sev] td[data-v='%s'] ~ td .pkg-row-cue" % host
                    cdp.js("document.querySelector(%s).click()" % json.dumps(cue))
                    selector = "[data-pkg-host='%s']" % host
                    self.assertTrue(cdp.wait_js("document.querySelectorAll(%s).length === 3" %
                                                json.dumps(selector + " [data-pkg-body] tr")))
            with self.subTest("Version and release compare numeric segments"):
                sel = "[data-pkg-host='constructor']"
                cdp.js("document.querySelector(%s).click()" % json.dumps(sel + " button[data-sort='1']"))
                self.assertEqual(cdp.js("Array.from(document.querySelectorAll(%s), td => td.textContent)" %
                                        json.dumps(sel + " tbody tr td:nth-child(2)")),
                                 ["2.0-2", "2.0-10", "10.0-1"])

    def test_chrome_interactive_and_no_side_scroll_light_dark_1280_800(self):
        import render_field_148 as r148
        browser = r148.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")

        tmp = tempfile.mkdtemp(prefix="sa-swpkg-br-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        work = os.path.join(tmp, "work")
        out_dir = os.path.join(tmp, "out")
        site_dir = os.path.join(tmp, "site")
        os.makedirs(work, exist_ok=True)

        h1 = "lnx01.corp.example.mil"
        h2 = "lnx02.corp.example.mil"
        evil_name = 'evil</script><img src=x onerror=window.__xss=1>'
        long_name = "python3-cryptography-vectors-test-helpers-enterprise-super-long-package-name-for-wrapping-check"
        long_ver = "1:36.0.1-4.el9_4.20261202.enterprise.extra.release"

        base_h1 = [
            ["bash", "0", "5.1.8", "9.el9", "x86_64"],
            ["openssl", "1", "3.0.7", "27.el9_4", "x86_64"],
            ["openssl-devel", "1", "3.0.7", "27.el9_4", "x86_64"],
            ["zlib", "0", "1.2.11", "40.el9", "x86_64"],
        ] + [["pkg-%03d" % i, "0", "1.0", "1.el9", "x86_64"] for i in range(40)]

        rows_h1 = [
            _rpm_row("bash", "(none)", "5.1.8", "9.el9", ts=1744416000),
            _rpm_row("jq", "(none)", "1.6", "16.el9", ts=1796083200),
            _rpm_row(long_name, "1", "36.0.1", "4.el9_4.20261202.enterprise.extra.release", arch="noarch", ts=1796083200),
            _rpm_row(evil_name, "(none)", "1.0", "1.el9", ts=1796083200),
            _rpm_row("openssl", "1", "3.0.7", "28.el9_4", ts=1796083200),
            _rpm_row("zlib", "(none)", "1.2.11", "40.el9", ts=1744416000),
        ] + [_rpm_row("pkg-%03d" % i, "(none)", "1.0", "1.el9", ts=1744416000) for i in range(40)]

        rows_h2 = [
            _rpm_row("bash", "(none)", "5.1.8", "9.el9", ts=1744416000),
            _rpm_row("curl", "(none)", "7.76.1", "29.el9_4", ts=1744416000),
        ]

        res = _run_sw_inventory(
            work, out_dir,
            {h1: _read_text(rows_h1), h2: _read_text(rows_h2)},
            baseline_hosts={
                h1: {"read_at": "2026-12-01T06:00:00Z", "packages": base_h1},
                h2: {"read_at": "2026-12-01T06:00:00Z", "packages": [["bash", "0", "5.1.8", "9.el9", "x86_64"], ["curl", "0", "7.76.1", "29.el9_4", "x86_64"]]},
            },
            not_read={"lnx03.corp.example.mil": "NOT REACHED - SSH timed out after 30s"},
        )
        sec = svf.sw_inventory_server_view(_server_view_input(res))
        report = dict(res["report"], sections=[sec] + list(res["report"]["sections"]))
        downloads = res["web_files"] + res["web_host_files"]

        for look in ("atlas", "brief", "ops", "glass"):
            raw = _render_look(look, report)
            _publish_local(site_dir, "%s/index.html" % look, raw, downloads, look)

        class QuietHandler(SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        handler = partial(QuietHandler, directory=site_dir)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_address[1]

        cdp = r148.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)

        # 1. Interactive checks on atlas (default look)
        cdp.set_viewport(1280, 900)
        cdp.go(base + "/atlas/index.html")
        self.assertTrue(cdp.wait_js("document.documentElement.classList.contains('js') && !!window.siteReportServers", timeout=10))
        time.sleep(0.15)

        # Collapsed by default + empty tbody (lazy)
        init_state = cdp.js("""(() => {
            const xrs = Array.from(document.querySelectorAll('table.srv-tbl tr.xr'));
            const bodies = Array.from(document.querySelectorAll('tbody[data-pkg-body]'));
            return {
                xss: !!window.__xss,
                allHidden: xrs.every(x => x.hidden),
                emptyBodies: bodies.every(b => b.children.length === 0),
                cueCount: document.querySelectorAll('.pkg-row-cue').length,
            };
        })()""")
        self.assertEqual(init_state, {"xss": False, "allHidden": True, "emptyBodies": True, "cueCount": 2})

        # Click lnx01 cue pill -> expands, renders lazily, changed rows first, escaping intact
        cdp.js("""(() => {
            const row = Array.from(document.querySelectorAll('table.srv-tbl tbody tr[data-sev]'))
              .find(r => r.textContent.includes('lnx01.corp.example.mil'));
            row.querySelector('.pkg-row-cue').click();
        })()""")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] tbody[data-pkg-body] tr').length === 47", timeout=10))

        expanded_info = cdp.js("""(() => {
            const p = document.querySelector('section.pkg-panel[data-pkg-host="lnx01.corp.example.mil"]');
            const trs = Array.from(p.querySelectorAll('tbody[data-pkg-body] tr'));
            const first6 = trs.slice(0, 6).map(tr => ({
                cls: tr.className,
                name: tr.querySelector('.pkg-n').textContent,
                ver: tr.cells[1].textContent,
                old: tr.querySelector('.pkg-old') ? tr.querySelector('.pkg-old').textContent : '',
                dt: tr.cells[3].textContent,
            }));
            const dl = p.querySelector('a.pkg-dl');
            return {
                xss: !!window.__xss,
                count: p.querySelector('.pkg-count').textContent,
                first6,
                dlHref: dl ? dl.getAttribute('href') : '',
                dlText: dl ? dl.textContent.trim() : '',
            };
        })()""")
        self.assertFalse(expanded_info["xss"])
        self.assertIn("Showing 47 of 47", expanded_info["count"])
        # Changed-first: 3 new (evil, jq, long_name) -> 1 upd (openssl with 'was 1:3.0.7-27.el9_4') -> 1 rem (openssl-devel) -> unchanged (bash)
        self.assertEqual([r["cls"] for r in expanded_info["first6"]], ["chg-new", "chg-new", "chg-new", "chg-upd", "chg-rem", ""])
        self.assertEqual(expanded_info["first6"][0]["name"], evil_name)
        self.assertEqual(expanded_info["first6"][3]["name"], "openssl")
        self.assertEqual(expanded_info["first6"][3]["old"], "was 1:3.0.7-27.el9_4")
        self.assertEqual(expanded_info["first6"][4]["name"], "openssl-devel")
        self.assertTrue(expanded_info["dlHref"].endswith("lnx01-packages-2026-12-02.csv"))
        self.assertEqual(expanded_info["dlText"], "Download this host's CSV")

        # Hosted CSV link actually downloads HTTP 200 with full package list
        csv_url = base + "/atlas/" + expanded_info["dlHref"]
        with urllib.request.urlopen(csv_url, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            csv_body = resp.read().decode("utf-8")
        self.assertIn("openssl", csv_body)
        self.assertIn(long_name, csv_body)

        # Changed button -> 5 rows; Clear -> back to 47
        cdp.js("document.querySelector('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] button[data-chg-mode=\"changed\"]').click()")
        chg_state = cdp.js("""(() => {
            const p = document.querySelector('section.pkg-panel[data-pkg-host="lnx01.corp.example.mil"]');
            return {
                rows: p.querySelectorAll('tbody[data-pkg-body] tr').length,
                count: p.querySelector('.pkg-count').textContent,
                clearHidden: p.querySelector('.pkg-clear').hidden,
            };
        })()""")
        self.assertEqual(chg_state["rows"], 5)
        self.assertIn("Showing 5 of 47", chg_state["count"])
        self.assertFalse(chg_state["clearHidden"])

        cdp.js("document.querySelector('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] .pkg-clear').click()")
        self.assertEqual(cdp.js("document.querySelectorAll('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] tbody[data-pkg-body] tr').length"), 47)

        # Filter box ('openssl') -> 2 rows; Sort by Package descending -> openssl-devel before openssl
        cdp.js("""(() => {
            const p = document.querySelector('section.pkg-panel[data-pkg-host="lnx01.corp.example.mil"]');
            const q = p.querySelector('.pkg-q');
            q.value = 'openssl';
            q.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        self.assertEqual(cdp.js("document.querySelectorAll('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] tbody[data-pkg-body] tr').length"), 2)
        cdp.js("document.querySelector('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] th button[data-sort=\"0\"]').click()")
        cdp.js("document.querySelector('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] th button[data-sort=\"0\"]').click()")
        desc_names = cdp.js("""Array.from(document.querySelectorAll('section.pkg-panel[data-pkg-host="lnx01.corp.example.mil"] tbody[data-pkg-body] .pkg-n')).map(e => e.textContent)""")
        self.assertEqual(desc_names, ["openssl-devel", "openssl"])

        # 2. Zero side-scroll gate across all 4 looks, light + dark, 1280 + 800, collapsed AND expanded
        failures = []
        for look in ("atlas", "brief", "ops", "glass"):
            for theme in ("light", "dark"):
                for width in (1280, 800):
                    cdp.set_viewport(width, 900)
                    cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])
                    cdp.go(base + "/%s/index.html" % look)
                    self.assertTrue(cdp.wait_js("document.documentElement.classList.contains('js') && !!window.siteReportServers", timeout=10))
                    cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                    time.sleep(0.15)
                    r_col = cdp.js("%s(%d)" % (CHECK_JS, width))
                    if r_col.get("offenders"):
                        failures.append((look, theme, width, "collapsed", r_col["offenders"]))
                    # Expand lnx01 (has long_name + long_ver + evil_name + changed rows)
                    cdp.js("""(() => {
                        const row = Array.from(document.querySelectorAll('table.srv-tbl tbody tr[data-sev]'))
                          .find(r => r.textContent.includes('lnx01.corp.example.mil'));
                        row.querySelector('.xb').click();
                    })()""")
                    self.assertTrue(cdp.wait_js("document.querySelectorAll('section.pkg-panel[data-pkg-host=\"lnx01.corp.example.mil\"] tbody[data-pkg-body] tr').length > 0", timeout=10))
                    time.sleep(0.15)
                    r_exp = cdp.js("%s(%d)" % (CHECK_JS, width))
                    if r_exp.get("offenders"):
                        failures.append((look, theme, width, "expanded", r_exp["offenders"]))
        if failures:
            lines = ["No-side-scroll gate failed for sw_inventory pkglist:"]
            for look, theme, width, state, offs in failures:
                lines.append("  %s [%s, %dpx, %s]:" % (look, theme, width, state))
                for o in offs[:6]:
                    lines.append("    - %-16s %-32s scroll=%s client=%s ovx=%s %r" % (
                        o["kind"], o["sel"], o["scrollW"], o["clientW"], o["overflowX"], o["text"]
                    ))
            self.fail("\n".join(lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
