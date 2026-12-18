#!/usr/bin/env python3
"""The portal's NetApp page (/portal/netapp): NetApp - refresh volume list's run in the report database (the payload
plugins/filter/ontap_live_filters.py makes, the writer roles/ontap_report/library/site_ontap_live_db.py, the growth math
plugins/module_utils/site_ontap_live.py), the portal's reader (roles/site_portal_stack/files/netapp_live.py), the page and
its answer (/portal/netapp, /api/netapp: the tab only with data, Expand... per volume with the survey's own choice and Check
preselected, the button off with its reason), the Run dialog's Job type (a template that asks it at launch) and the
strict CSP (no inline script). SQLite stands in for MySQL. Made-up data: tests/netapp/live_fixture.py. Placeholders only.
  python3 tests/test_netapp_live.py"""
import datetime
import json
import os
import re
import sys
import tempfile
import shutil
import subprocess
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
sys.path[:0] = [os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter"), FILES, HERE,
                os.path.join(HERE, "netapp"), os.path.join(HERE, "site_portal")]
from pymysql.converters import escape_string
import site_report_db  # noqa: E402
import site_ontap_live as L  # noqa: E402
import ansible.module_utils  # noqa: E402
for _n, _m in (("site_report_db", site_report_db), ("site_ontap_live", L)):
    sys.modules.setdefault("ansible.module_utils." + _n, _m)
    setattr(ansible.module_utils, _n, _m)
sys.path.insert(0, os.path.join(ROOT, "roles", "ontap_report", "library"))
import site_ontap_live_db as ldb  # noqa: E402
import ontap_live_filters as lf  # noqa: E402
import ontap_expand_filters as ef  # noqa: E402
import live_fixture as fx  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402
import site_portal as sp  # noqa: E402
import netapp_live as nl  # noqa: E402

GB = 1024 ** 3


def sqlite_schema(sql):
    sql = sql.replace("CREATE TABLE IF NOT EXISTS", "CREATE TABLE")
    sql = sql.replace("run_id BIGINT NOT NULL AUTO_INCREMENT", "run_id INTEGER")
    sql = re.sub(r", KEY \w+ \([^)]*\)", "", sql)
    return sql.split(" ENGINE=")[0]


class Lite(object):
    """A SQLite session that takes the writer's MySQL statements (%s marks; ON DUPLICATE KEY dropped)."""

    def __init__(self, tables=True):
        import sqlite3
        self.db = sqlite3.connect(":memory:", detect_types=0, check_same_thread=False)
        if tables:
            for c in ldb.CREATE:
                self.db.execute(sqlite_schema(c))

    # field 1.164.0: the EE driver's connection has no escape_string - the fake has none either

    def cursor(self):
        db = self.db

        class C(object):
            lastrowid = None
            rows = []

            def _sql(self, sql):
                sql = re.sub(r" ON DUPLICATE KEY UPDATE .*$", "", sql)
                if sql.startswith("START TRANSACTION"):
                    return "SELECT 1"
                return sql.replace("%s", "?")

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
        return C()

    def commit(self):
        self.db.commit()

    def rollback(self):
        pass

    def close(self):
        pass


def payload(hours_ago=0.0, new=True, health=True, perf=True):
    lst, found = fx.listed(hours_ago, new=new)
    texts = ef.ontap_expand_choices(lst["choices"], found)["choices"]
    return lf.ontap_live_payload({"list": lst, "choices": texts, "found": found, "collected": fx.collected() if (health or perf) else {},
                                  "health": health, "perf": perf, "opts": fx.OPTS}), texts


def fill(db=None, hours=(48, 36, 24, 12, 6, 3, 1, 0), now=None, opts=None):
    """Runs of the list hours ago (oldest first); vol_new01 only in the last two hours. opts: the page's settings (fx.OPTS)."""
    db = db or Lite()
    opts = opts or fx.OPTS
    now = now or fx.at(0)
    for h in hours:
        p, _t = payload(h, new=h <= 2)
        rid, _v, _a, _p, _parts = ldb.write(db, now - datetime.timedelta(hours=h), 9000 + int(100 - h), 58, p, "NetApp - expand a volume",
                                            "ontap_expand_volume", opts)
        ldb.rate_all(db, now - datetime.timedelta(hours=h), rid, opts)
    db.commit()
    return db


class ReadTimeout(unittest.TestCase):
    """Codex 1.127.0 P2: the writer's session gives up on a database that stops answering (20 s an answer)."""

    def test_the_writer_asks_a_read_timeout_and_the_helper_passes_it(self):
        self.assertEqual(ldb.connect_args({"host": "h", "read_timeout": 0})["read_timeout"], 20)
        self.assertEqual(ldb.connect_args({"host": "h", "read_timeout": 5})["read_timeout"], 5)
        got = {}

        def fake(**kw):
            got.update(kw)
            raise RuntimeError("stop here")
        old = site_report_db.pymysql.connect
        site_report_db.pymysql.connect = fake
        try:
            with self.assertRaises(RuntimeError):
                site_report_db.connect(ldb.connect_args({"host": "127.0.0.1", "port": 1, "user": "u", "password": "p", "database": "d",
                                                         "tls": False, "ca_file": "", "connect_timeout": 10}))
        finally:
            site_report_db.pymysql.connect = old
        self.assertEqual((got["read_timeout"], got["write_timeout"]), (20, 20))


class Growth(unittest.TestCase):
    """site_ontap_live: the slope from the database's sums, the days, the statuses."""

    def sums(self, pts, now_s):
        x = [(t - now_s) / 86400.0 for t, _y in pts]
        y = [v for _t, v in pts]
        return (len(pts), min(t for t, _ in pts), max(t for t, _ in pts), sum(x), sum(y), sum(a * a for a in x), sum(a * b for a, b in zip(x, y)))

    def test_rate_is_the_least_squares_slope(self):
        now = 1_800_000_000
        pts = [(now - h * 3600, 100 + 12.0 * (24 - h) / 24.0) for h in (24, 18, 12, 6, 0)]
        g, why = L.rate(*self.sums(pts, now))
        self.assertAlmostEqual(g, 12.0, places=6)
        self.assertEqual(why, "")

    def test_no_rate_before_3_points_or_6_hours(self):
        now = 1_800_000_000
        g, why = L.rate(*self.sums([(now - 3600, 1.0), (now, 2.0)], now))
        self.assertIsNone(g)
        self.assertEqual(why, "rate after 6 h (2 of 3 points)")
        g, why = L.rate(*self.sums([(now - 1800, 1.0), (now - 900, 2.0), (now, 3.0)], now))
        self.assertIsNone(g)                                    # three points over 30 minutes: noise, not a rate
        self.assertEqual(why, "rate after 6 h (3 of 3 points)")
        self.assertIsNotNone(L.rate(*self.sums([(now - 7 * 3600, 1.0), (now - 3600, 2.0), (now, 3.0)], now))[0])

    def test_points_that_do_not_move_are_not_filling(self):
        # MySQL's sums of three equal points leave a residue (the page read "+0.0" and 168,943,631,805,359 days)
        now = 1_800_000_000
        n, t0, t1, sx, sy, sxx, sxy = self.sums([(now - 86400, 1843.2), (now - 43200, 1843.2), (now, 1843.2)], now)
        g, why = L.rate(n, t0, t1, sx, sy, sxx, sxy + 1e-10 * sy)
        self.assertEqual((g, why), (0.0, ""))
        self.assertIsNone(L.days_until(205 * GB, g))
        self.assertIsNone(L.days_until(5.8 * 1024 * GB, 1e-9))                  # a rounding residue that got through: not filling
        self.assertIsNone(L.days_until(100 * GB, 0.005))                         # under 10 MB a day
        g, _why = L.rate(*self.sums([(now - 86400, 1843.2), (now - 43200, 1843.25), (now, 1843.3)], now))
        self.assertAlmostEqual(g, 0.1, places=6)                                # a small real growth stays

    def test_days_until(self):
        self.assertAlmostEqual(L.days_until(100 * GB, 10.0), 10.0)
        self.assertIsNone(L.days_until(100 * GB, -1.0))
        self.assertIsNone(L.days_until(100 * GB, None))
        self.assertEqual(L.days_until(0, 5.0), 0.0)

    def test_statuses_from_the_settings(self):
        o = fx.OPTS
        self.assertEqual(L.volume_status(96.0, None, o), "critical")
        self.assertEqual(L.volume_status(86.0, 500, o), "warning")
        self.assertEqual(L.volume_status(50.0, 5, o), "critical")              # under 85 %, but full within 7 days
        self.assertEqual(L.volume_status(50.0, 20, o), "warning")
        self.assertEqual(L.volume_status(50.0, None, o), "ok")
        self.assertEqual(L.aggr_status(91.0, o), "critical")
        self.assertEqual(L.aggr_status(86.0, o), "warning")
        self.assertEqual(L.aggr_status(70.0, o), "ok")                         # 1.128.0: used % only, never the days until a limit


class Payload(unittest.TestCase):
    """ontap_live_filters: the list's entries with their own survey text (by its key, never by position), the parts."""

    def test_each_entry_gets_its_own_choice_by_key(self):
        p, texts = payload()
        offered = [v for v in p["volumes"] if v["offered"]]
        self.assertEqual(len(offered), len(texts))
        for v in offered:
            k = ef.X.parse_choice(v["choice"])
            self.assertEqual((k["address"], k["svm"], k["volume"], k["lun"]), (v["address"], v["svm"], v["volume"], v["lun"]))
        ds = [v for v in p["volumes"] if v["volume"] == "vol_ds03"][0]
        self.assertEqual((ds["datastore"], ds["ds_kind"]), ("DS-SITEA-03", "VMFS"))       # found[] is in the list's own order
        self.assertEqual((ds["full_src"], ds["thick"]), ("datastore", True))

    def test_a_choice_cut_by_max_choices_is_said(self):
        lst, found = fx.listed()
        texts = ef.ontap_expand_choices(lst["choices"], found, 3)["choices"]
        p = lf.ontap_live_payload({"list": lst, "choices": texts, "found": found, "opts": fx.OPTS})
        cut = [v for v in p["volumes"] if not v["offered"] and not v["root"] and v["why"].startswith("not in the survey")]
        self.assertTrue(cut)
        self.assertEqual(p["parts"], {})                          # health and perf off: no parts

    def test_excluded_volumes_keep_their_reason_and_sizes(self):
        p, _t = payload()
        dp = [v for v in p["volumes"] if v["volume"] == "vol_ds02_dst"][0]
        self.assertFalse(dp["offered"])
        self.assertIn("SnapMirror destination", dp["why"])
        self.assertEqual(dp["size"], 2048 * GB)
        self.assertTrue([v for v in p["volumes"] if v["volume"] == "vol0"][0]["root"])

    def test_virtual_disk_health(self):
        import yaml
        with open(os.path.join(ROOT, "roles/ontap_report/vars/main.yml")) as f:
            queries = yaml.safe_load(f)["_ontap_live_health_queries"]
        self.assertTrue({"type", "class"}.issubset(next(q["fields"] for q in queries if q["key"] == "disks")))
        data = {"nodes": {"records": [{"name": "select", "model": "FDvM300"}]},
                "disks": {"records": [{"node": {"name": "select"}},
                                      {"node": {"name": "vm"}, "class": "VIRTUAL"},
                                      {"node": {"name": "bad"}, "type": "VmDisk", "state": "broken"},
                                      {"node": {"name": "copy"}, "type": "vmdisk", "state": "copy"}]}}
        rows = lf._disks([{"_name": "c1", "data": data}], {"min_spares": 2})["rows"]
        self.assertEqual({r["node"]: r["st"] for r in rows},
                         {"select": "info", "vm": "info", "bad": "critical", "copy": "warning"})
        for row in rows:
            self.assertIn("virtual ONTAP: no spare disks expected - the hypervisor's storage protects the data", row["why"])
            self.assertNotIn("no spare disk left", row["why"])

    def test_health_parts(self):
        p, _t = payload()
        sm = p["parts"]["snapmirror"]
        self.assertEqual((sm["counts"]["all"], sm["counts"]["broken"], sm["counts"]["lagging"], sm["counts"]["transferring"]), (5, 1, 1, 1))
        self.assertEqual([(r["word"], r["st"]) for r in sm["rows"][:3]], [("Broken off", "critical"), ("Lagging", "warning"), ("Transferring", "ok")])
        lag = sm["rows"][1]
        self.assertEqual((lag["sched"], lag["per"]), ("hourly", 3600))
        disks = {(d["cluster"], d["node"]): d for d in p["parts"]["disks"]["rows"]}
        c201 = disks[("cluster2", "cluster2-01")]
        self.assertEqual((c201["st"], c201["failed"], c201["rebuild"], c201["spares"]), ("critical", 1, 1, 0))
        self.assertIn("no spare disk left", c201["why"])
        ems = p["parts"]["ems"]
        self.assertEqual(ems["rows"][0]["ev"], "monitor.volume.nearlyFull")                # worst severity first, then newest
        self.assertEqual({r["ev"]: r["n"] for r in ems["rows"]}["wafl.vol.autoSize.fail"], 2)  # the same event on the same node once
        self.assertNotIn("old.event", [r["ev"] for r in ems["rows"]])                      # older than ontap_ems_hours
        self.assertNotIn("secd.ldap.noServers", [r["ev"] for r in ems["rows"]])            # no SVM has an LDAP client there
        self.assertEqual(ems["counts"]["left_out"], 1)
        cl = {c["name"]: c for c in p["parts"]["clusters"]["rows"]}
        self.assertEqual((cl["cluster1"]["st"], cl["cluster2"]["st"]), ("ok", "critical"))
        self.assertEqual(cl["cluster1"]["ontap"], "9.14.1P3")
        perf = p["parts"]["perf"]
        top = sorted(perf["rows"], key=lambda r: -r["lat"])[0]
        self.assertEqual((top["vol"], top["lat"], top["st"]), ("vol_ds07", 22.4, "critical"))
        self.assertNotIn(("vol_ds03", ""), [(r["vol"], r["lun"]) for r in perf["rows"]])   # a volume of LUNs: its LUNs are the rows
        self.assertEqual([r["ds"] for r in perf["rows"] if r["vol"] == "vol_ds03"], ["DS-SITEA-03"])
        self.assertEqual(perf["counts"]["sample"], "PT15S")

    def test_a_cluster_not_read_is_said_in_every_part(self):
        col = fx.collected()
        col["clusters"][1] = {"address": fx.C2, "reachable": False, "error": "no answer on port 443"}
        lst, found = fx.listed()
        p = lf.ontap_live_payload({"list": lst, "choices": [], "found": found, "collected": col, "health": True, "perf": True, "opts": fx.OPTS})
        for part in ("snapmirror", "nodes", "disks", "ems", "perf"):
            self.assertIn("%s: no answer on port 443" % fx.C2, p["parts"][part]["errors"])
        reads = {c["cluster"]: c for c in p["parts"]["snapmirror"]["reads"]}
        self.assertEqual(reads["cluster2"], {"cluster": "cluster2", "address": fx.C2, "error": "no answer on port 443"})
        self.assertFalse(reads["cluster1"]["error"])
        # its name from the list (1.128.0, Neon P2) - the address when the list did not read it either
        self.assertEqual([c["st"] for c in p["parts"]["clusters"]["rows"] if c["name"] == "cluster2"], ["critical"])
        col = fx.collected()
        col["clusters"][0]["data"]["nodes"] = {"records": [], "error": "HTTP 404: API not found"}
        p = lf.ontap_live_payload({"list": lst, "choices": [], "found": found, "collected": col, "health": True, "opts": fx.OPTS})
        c1 = [c for c in p["parts"]["clusters"]["rows"] if c["name"] == "cluster1"][0]
        self.assertEqual((c1["st"], c1["why"]), ("unknown", "its nodes were not read"))       # never "healthy" unread

    def test_period_of_a_schedule(self):
        self.assertEqual(lf.period_seconds({"cron": {"minutes": [5]}}), 3600)
        self.assertEqual(lf.period_seconds({"cron": {"minutes": [0], "hours": [0, 12]}}), 43200)
        self.assertEqual(lf.period_seconds({"interval": "PT15M"}), 900)
        self.assertIsNone(lf.period_seconds(None))
        # Neon 1.127.x P2: an interval schedule read without its interval (fallback fields name, cron), or an empty cron: not
        # known - never "every minute" (that made every SnapMirror lag after 2 minutes)
        self.assertIsNone(lf.period_seconds({"name": "5min", "type": "interval"}))
        self.assertIsNone(lf.period_seconds({"name": "5min", "cron": {}}))

    def review_payload(self, edit, health=True, perf=True):
        col = fx.collected()
        edit(col)
        lst, found = fx.listed()
        return lf.ontap_live_payload({"list": lst, "choices": [], "found": found, "collected": col, "health": health, "perf": perf, "opts": fx.OPTS})

    def test_a_rebuild_on_partitioned_disks_is_said(self):
        # Neon 1.127.x P2: ADP (shared) disks with one reconstructing: warning "rebuilding", never ok
        def edit(col):
            col["clusters"][0]["data"]["disks"]["records"] = [
                {"name": "1.0.%d" % i, "state": "reconstructing" if i == 3 else "present", "container_type": "shared",
                 "home_node": {"name": "cluster1-01"}} for i in range(6)]
        rows = [r for r in self.review_payload(edit)["parts"]["disks"]["rows"] if r["node"] == "cluster1-01"]
        self.assertEqual(rows[0]["st"], "warning")
        self.assertIn("rebuilding", rows[0]["why"])

    def test_each_lun_its_own_datastore_in_performance(self):
        # Neon 1.127.x P2: vol_ds01's lun2 is on DS-SITEA-01-B, never its volume's first datastore
        def edit(col):
            recs = col["clusters"][0]["data"]["perf_luns"]["records"]
            r2 = json.loads(json.dumps([r for r in recs if r["name"] == "/vol/vol_ds01/lun1"][0]))
            r2["name"] = "/vol/vol_ds01/lun2"
            recs.append(r2)
        rows = self.review_payload(edit)["parts"]["perf"]["rows"]
        self.assertEqual(sorted((r["lun"], r["ds"]) for r in rows if r["vol"] == "vol_ds01"),
                         [("lun1", "DS-SITEA-01"), ("lun2", "DS-SITEA-01-B")])
        self.assertEqual([r["ds"] for r in rows if r["vol"] == "vol_ds07"], ["DS-SITEA-07"])          # an NFS volume: its own

    def test_performance_keeps_the_cluster_names_without_the_health_parts(self):
        # Neon 1.127.x P2: ontap_live_health off - /api/cluster not read; the names come from the list
        def edit(col):
            for c in col["clusters"]:
                c["data"].pop("cluster", None)
        rows = self.review_payload(edit, health=False)["parts"]["perf"]["rows"]
        self.assertTrue(rows)
        self.assertEqual(sorted(set(r["cluster"] for r in rows)), ["cluster1", "cluster2"])


class LiveDbTask(unittest.TestCase):
    """Neon 1.127.x P2: roles/ontap_report/tasks/live_db.yml's expand_template with no expand template ([]): '' - never a
    failed task (first of an empty list)."""

    def test_expand_template_of_each_shape(self):
        import jinja2
        text = open(os.path.join(ROOT, "roles", "ontap_report", "tasks", "live_db.yml")).read()
        m = re.search(r"    expand_template: >-\n((?:      .*\n)+)", text)
        expr = "".join(l[6:] for l in m.group(1).splitlines(True)).strip()
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        for v, want in (([], ""), ("", ""), (["NetApp - expand a volume"], "NetApp - expand a volume"),
                        ([{"template": "Expand B", "kind": "job"}], "Expand B"), ("Expand C", "Expand C")):
            self.assertEqual(env.from_string(expr).render(ontap_expand_templates=v).strip(), want, v)


class Writer(unittest.TestCase):
    """site_ontap_live_db: the run, the volumes, the aggregates, the points, the growth, the parts, the pruning."""

    def test_round_trip_with_growth(self):
        db = fill()
        q = lambda s, *a: db.db.execute(s, a).fetchall()        # noqa: E731
        rid = q("SELECT MAX(run_id) FROM ontap_live_run")[0][0]
        self.assertEqual(q("SELECT COUNT(*) FROM ontap_live_run")[0][0], 8)
        g = dict(((r[0], r[1]), r[2:]) for r in q("SELECT volume, lun, growth_gb_day, days_full, rate_why, status FROM ontap_live_volume WHERE run_id = ?", rid))
        self.assertAlmostEqual(g[("vol_ds03", "/vol/vol_ds03/lun1")][0], 18.2, places=3)
        self.assertAlmostEqual(g[("vol_ds03", "/vol/vol_ds03/lun1")][1], (2048 - 1974) / 18.2, places=2)
        self.assertEqual(g[("vol_ds03", "/vol/vol_ds03/lun1")][3], "critical")
        self.assertAlmostEqual(g[("vol_ds01", "/vol/vol_ds01/lun2")][0], 22.5 / 2, places=3)  # each LUN its own rate (its datastore's used)
        self.assertIsNone(g[("vol_ds05", "")][1])                                            # shrinking: not filling
        self.assertLess(g[("vol_ds05", "")][0], 0)
        self.assertIsNone(g[("vol_new01", "/vol/vol_new01/lun1")][0])                        # 2 points in 1 h: no rate yet
        self.assertEqual(g[("vol_new01", "/vol/vol_new01/lun1")][2], "rate after 6 h (2 of 3 points)")
        a = dict((r[0], r[1:]) for r in q("SELECT aggr, growth_gb_day, days_limit, days_full, status FROM ontap_live_aggr WHERE run_id = ?", rid))
        self.assertAlmostEqual(a["aggr2_c2n2"][0], 28, places=2)
        self.assertAlmostEqual(a["aggr2_c2n2"][1], 21.6 * 1024 * (97 - 91.2) / 100.0 / 28, delta=0.05)
        self.assertEqual(a["aggr2_c2n2"][3], "critical")
        parts = [r[0] for r in q("SELECT part FROM ontap_live_part WHERE run_id = ? ORDER BY part", rid)]
        self.assertEqual(parts, ["clusters", "disks", "ems", "nodes", "perf", "sm_summary", "snapmirror"])
        run = q("SELECT expand_template, expand_question, volumes, offered FROM ontap_live_run WHERE run_id = ?", rid)[0]
        self.assertEqual(run[:2], ("NetApp - expand a volume", "ontap_expand_volume"))
        obj = q("SELECT pt_obj FROM ontap_live_volume WHERE run_id = ? AND lun = '/vol/vol_ds01/lun1'", rid)[0][0]
        self.assertEqual(q("SELECT COUNT(*) FROM ontap_live_point WHERE kind = 'volume' AND obj = ?", obj)[0][0], 8)   # one a run, each LUN
        src = dict(((r[0], r[1]), r[2]) for r in q("SELECT volume, lun, full_src FROM ontap_live_volume WHERE run_id = ?", rid))
        self.assertEqual((src[("vol_ds03", "/vol/vol_ds03/lun1")], src[("vol_new01", "/vol/vol_new01/lun1")], src[("vol_home", "")]),
                         ("datastore", "LUN", "volume"))

    def test_p2_a_history_per_source_and_uuid(self):
        """vCenter lost: the LUN's blocks written start a history of their own - no jump inside one, no false rate"""
        db = fill(hours=(48, 24, 12, 6))
        now = fx.at(0)
        lst, found = fx.listed(0, new=False)
        texts = ef.ontap_expand_choices(lst["choices"], found)["choices"]
        p = lf.ontap_live_payload({"list": lst, "choices": texts, "found": [{}] * len(found), "opts": fx.OPTS})     # no vCenter
        rid = ldb.write(db, now, 9200, 58, p, EXPAND, "ontap_expand_volume", fx.OPTS)[0]
        ldb.rate_all(db, now, rid, fx.OPTS)
        r = db.db.execute("SELECT full_src, growth_gb_day, rate_why FROM ontap_live_volume WHERE run_id = ? AND volume = 'vol_ds03'", (rid,)).fetchone()
        self.assertEqual(r[0], "LUN")
        self.assertIsNone(r[1])                                                      # a new history: one point, no rate
        self.assertIn("(1 of 3 points)", r[2])

    def test_p2_a_pre_release_table_gets_its_missing_column(self):
        """the schema check: every column of this release, a missing one added with ALTER TABLE (a fake cursor)"""
        sent = []

        class Cur(object):
            def __init__(self):
                self.rows = []

            def execute(self, sql, args=()):
                sent.append((sql, args))
                if "information_schema.tables" in sql:
                    self.rows = [(t,) for t in ldb.TABLES]
                elif "information_schema.columns" in sql:
                    table = args[0]
                    self.rows = [(n,) for n, _d in ldb.columns([c for c in ldb.CREATE if (" %s (" % table) in c][0])[1] if n not in ("pt_obj", "size_source")]
                elif "FROM schema_version" in sql:
                    self.rows = [(1,)]
                else:
                    self.rows = []

            def fetchall(self):
                return self.rows

        class Conn(object):
            def cursor(self):
                return Cur()

            def commit(self):
                pass
        self.assertEqual(ldb.schema(Conn(), True), (True, False))
        alters = ["ALTER TABLE ontap_live_volume ADD COLUMN pt_obj CHAR(40) NOT NULL DEFAULT ''",
                  "ALTER TABLE ontap_live_snapshot ADD COLUMN size_source VARCHAR(4) NOT NULL DEFAULT 'rest'"]
        self.assertEqual([q for q, _a in sent if q.startswith("ALTER")], alters)
        with self.assertRaises(RuntimeError) as e:
            ldb.schema(Conn(), False)
        self.assertIn("ontap_live_volume lacks pt_obj", str(e.exception))
        self.assertIn("ALTER TABLE ontap_live_volume ADD COLUMN pt_obj CHAR(40) NOT NULL DEFAULT '';", open(os.path.join(ROOT, "docs", "REPORT_DATABASE.md")).read())
        # one table missing (made now), another lacking a column: the column added after the tables are made
        sent.clear()
        orig = Cur.execute

        def execute(self_, sql, args=()):
            orig(self_, sql, args)
            if "information_schema.tables" in sql:
                self_.rows = [(t,) for t in ldb.TABLES if t != "ontap_live_part"]
        Cur.execute = execute
        self.assertEqual(ldb.schema(Conn(), True), (True, True))
        self.assertTrue([q for q, _a in sent if q.startswith("CREATE TABLE IF NOT EXISTS ontap_live_part")])
        self.assertEqual([q for q, _a in sent if q.startswith("ALTER")], alters)

    def test_day_summary_uses_successful_fallback_and_marks_missing_sources(self):
        c = {"_name": "SITEA", "data": {"snapmirror_cli": {"error": "denied"}, "snapmirror_src_cli": {"error": "denied"},
                                        "snapmirror_src": {"records": []}, "snapmirror": {"records": [
                                            {"source": {"path": "a:v"}, "destination": {"path": "b:v"}, "healthy": True}]}}}
        db = Lite()
        for source_failed, expected in ((False, "ok"), (True, "unknown")):
            if source_failed:
                c["data"]["snapmirror_src"] = {"error": "denied"}
            part = lf._snapmirror([c], {})
            rid, *_ = ldb.write(db, fx.at(0), 1, 1, {"parts": {"snapmirror": part}})
            summary, = db.db.execute("SELECT body FROM ontap_live_part WHERE run_id=? AND part='sm_summary'", (rid,)).fetchone()
            self.assertEqual(json.loads(summary)["worst"], expected)
            self.assertEqual(json.loads(summary)["counts"]["incomplete"], source_failed)

    def test_partial_rest_keeps_unhealthy_relationship(self):
        c = {"_name": "SITEA", "data": {"snapmirror_cli": {"error": "denied"}, "snapmirror_src": {"records": []},
             "snapmirror": {"records": [{"source": {"path": "a:v"}, "destination": {"path": "b:v"}, "healthy": False}],
                            "error": "page two failed"}}}
        part = lf._snapmirror([c], {})
        self.assertEqual([(r["src"], r["st"]) for r in part["rows"]], [("a:v", "critical")])
        self.assertTrue(part["counts"]["incomplete"])
        self.assertIn("page two failed", " ".join(part["errors"]))

    def test_two_partial_lists_mark_the_run_incomplete(self):
        # 1.159.5 scope cut: the two lists are never merged; one is kept and the run says it is incomplete
        cli = {"source_path": "a:v", "destination_path": "b:v", "healthy": "true", "lag_time": "PT1H"}
        rest = {"source": {"path": "a:v"}, "destination": {"path": "b:v"}, "healthy": False}
        data = {"snapmirror_cli": {"records": [cli], "error": "page two failed"},
                "snapmirror": {"records": [rest], "truncated": True}, "snapmirror_src": {"records": []}}
        part = lf._snapmirror([{"_name": "SITEA", "data": data}], {})
        self.assertEqual(len(part["rows"]), 1)
        self.assertTrue(part["counts"]["incomplete"])
        self.assertIn("page two failed", " ".join(part["errors"]))

    def test_ambiguous_source_in_either_order(self):
        paths = {"source_path": "a:v", "destination_path": "b:v"}
        dest = {"_name": "SITED", "data": {"snapmirror_cli": {"records": [paths]}, "snapmirror_src_cli": {"records": []}}}
        for names in (["SITEA", "SITEB"], ["SITEB", "SITEA"]):
            sources = [{"_name": name, "data": {"snapmirror_cli": {"records": []},
                        "snapmirror_src_cli": {"records": [paths]}}} for name in names]
            row, = lf._snapmirror([dest] + sources, {})["rows"]
            self.assertEqual(row["src_cluster"] or "?", "?")

    def test_day_and_run_use_portal_lag_thresholds(self):
        c = {"_name": "SITEA", "data": {"snapmirror_cli": {"records": [
            {"source_path": "a:v", "destination_path": "b:v", "healthy": True, "lag_time": "PT60H"}]},
            "snapmirror_src_cli": {"records": []}}}
        db = Lite()
        reader = nl.Database(lambda: db)
        part = lf._snapmirror([c], {})
        self.assertEqual(part["rows"][0]["st"], "critical")
        rid, *_ = ldb.write(db, fx.at(0), 1, 1, {"parts": {"snapmirror": part}})
        for opts, expected in (({}, "warning"), ({"snapmirror_lag_warn_hours": 70}, "ok"),
                               ({"snapmirror_lag_crit_hours": 59}, "critical")):
            saved = sp.snapmirror_page.build_saved_doc(reader.snapmirror_run(rid), opts)
            self.assertEqual(saved["rows"][0]["st"], expected)
            day = reader.snapmirror_days(fx.at(0).date(), datetime.timezone.utc, opts=opts)[-1]
            self.assertEqual(day["worst"], expected)
        db.db.execute("UPDATE ontap_live_part SET body=? WHERE part='sm_summary'", ('{"worst":"critical"}',))
        self.assertEqual(reader.snapmirror_days(fx.at(0).date(), datetime.timezone.utc)[-1]["worst"], "critical")

    def test_packet_limit_reserves_space_for_query(self):
        db = Lite()
        part = {"counts": {"all": 2}, "rows": [{"why": "x" * 900000}] * 2}
        cur = db.cursor()
        cur.execute = lambda sql: None
        cur.rows = [(2 * 1024 * 1024,)]
        body, notice = ldb._snapmirror_body(part, db, cur)
        self.assertLessEqual(len(escape_string(body)), 1536 * 1024)
        self.assertEqual(notice, "SnapMirror list cut at 1")
        # A small packet never stops the refresh: 1 MiB still saves an empty list, a tiny one saves none (said).
        cur.rows = [(1024 * 1024,)]
        body, notice = ldb._snapmirror_body({"counts": {"all": 0}, "rows": []}, db, cur)
        self.assertEqual((json.loads(body)["rows"], notice), ([], ""))
        cur.rows = [(40,)]
        body, notice = ldb._snapmirror_body(part, db, cur)
        self.assertEqual((body, notice), (None, "SnapMirror list not saved: max_allowed_packet too small"))
        # SQLite rejects the MySQL setting query, so the 12 MiB fallback keeps both rows.
        body, notice = ldb._snapmirror_body(part, db, db.cursor())
        self.assertEqual((len(json.loads(body)["rows"]), notice), (2, ""))

    def test_large_snapmirror_run_is_saved_with_cut_notice_and_small_index(self):
        db = Lite()
        run, _ = payload()
        part = run["parts"]["snapmirror"]
        row = dict(part["rows"][0], why="""\\"'""" * 100)
        packet = 16 * 1024 * 1024
        cursor = db.cursor()
        execute = cursor.execute
        packet_reads = []

        def packet_execute(sql, args=()):
            if sql == "SELECT @@max_allowed_packet":
                packet_reads.append(sql)
                cursor.rows = [(packet,)]
                return
            if sql == ldb.INSERT_PART:
                self.assertLess(len(sql) + len(escape_string(args[2])), packet)
            return execute(sql, args)

        cursor.execute = packet_execute
        db.cursor = lambda: cursor
        part.update(rows=[dict(row, dst="svm:vol%d" % i) for i in range(20000)], errors=[])
        part["counts"].update(all=20000, incomplete=False)
        notices = []
        rid, volumes, *_ = ldb.write(db, fx.at(0), 1, 1, run, notices=notices)
        db.commit()
        self.assertGreater(volumes, 0)
        bodies = dict(db.db.execute("SELECT part, body FROM ontap_live_part WHERE run_id=?", (rid,)))
        self.assertLessEqual(len(escape_string(bodies["snapmirror"]).encode()), 12 * 1024 * 1024)
        self.assertEqual(len(packet_reads), 1)
        kept = json.loads(bodies["snapmirror"])
        self.assertGreater(len(kept["rows"]), 0)
        self.assertLess(len(kept["rows"]), 20000)
        self.assertEqual(notices, ["SnapMirror list cut at %d" % len(kept["rows"])])
        self.assertIn(notices[0], kept["errors"])
        self.assertTrue(kept["counts"]["incomplete"])
        self.assertTrue(json.loads(bodies["sm_summary"])["counts"]["incomplete"])
        queries = []
        db.db.set_trace_callback(queries.append)
        reader = nl.Database(lambda: db)
        day, zone = fx.at(0).date(), datetime.timezone.utc
        self.assertEqual(reader.snapmirror_days(day, zone)[-1]["runs"], 1)
        self.assertEqual(reader.snapmirror_runs(day, zone)[0]["run_id"], rid)
        selects = [q for q in queries if "JOIN ontap_live_part" in q]
        self.assertEqual(len(selects), 2)
        self.assertIn("s.body", selects[0])
        self.assertTrue(all("p.body" not in q for q in selects))

    def test_prune(self):
        db = fill()
        now = fx.at(0)
        rid = db.db.execute("SELECT MAX(run_id) FROM ontap_live_run").fetchone()[0]
        out = ldb.prune(db, now, rid, 1, 10, snapmirror_days=0)
        self.assertEqual(out["runs"], 4)                                                     # 48, 36, 24 and 12 h ago
        self.assertEqual(db.db.execute("SELECT COUNT(*) FROM ontap_live_volume WHERE run_id NOT IN (SELECT run_id FROM ontap_live_run)").fetchone()[0], 0)
        self.assertEqual(db.db.execute("SELECT COUNT(*) FROM ontap_live_point WHERE at_s < ?", (ldb.epoch(now) - 86400,)).fetchone()[0], 0)
        self.assertEqual(ldb.prune(db, now + datetime.timedelta(days=30), rid, 0, 1)["runs"], 3)    # the newest is always kept
        self.assertEqual(db.db.execute("SELECT COUNT(*) FROM ontap_live_run").fetchone()[0], 1)

    def test_prune_snapmirror_windows_in_chunks(self):
        now = fx.at(0)
        db = fill(hours=(337, 336, 300, 240, 120, 49, 48, 0), now=now)
        # One run in the history window has no SnapMirror list.
        db.db.execute("DELETE FROM ontap_live_part WHERE run_id = 4 AND part = 'snapmirror'")

        def ids(table):
            return {r[0] for r in db.db.execute("SELECT DISTINCT run_id FROM " + table)}

        with patch.object(ldb, "CHUNK", 2):
            self.assertEqual(ldb.prune(db, now, 8, 0, 48)["runs"], 2)
        self.assertEqual(ids("ontap_live_run"), {2, 3, 5, 6, 7, 8})
        self.assertEqual(ids("ontap_live_volume"), {7, 8})
        self.assertEqual(ids("ontap_live_aggr"), {7, 8})
        parts = set(db.db.execute("SELECT run_id, part FROM ontap_live_part"))
        self.assertEqual({pair for pair in parts if pair[0] < 7}, {(i, part) for i in (2, 3, 5, 6) for part in ("snapmirror", "sm_summary")})
        self.assertIn((7, "nodes"), parts)
        self.assertIn((8, "snapmirror"), parts)
        self.assertEqual(ldb.prune(db, now, 8, 0, 48)["runs"], 0)
        self.assertEqual(ldb.prune(db, now + datetime.timedelta(days=15), 8, 0, 48)["runs"], 5)
        for table in ("ontap_live_run", "ontap_live_volume", "ontap_live_aggr", "ontap_live_part"):
            self.assertEqual(ids(table), {8})
        self.assertIn((8, "nodes"), set(db.db.execute("SELECT run_id, part FROM ontap_live_part")))

    def test_the_statements_in_the_doc_are_the_modules(self):
        doc = open(os.path.join(ROOT, "docs", "REPORT_DATABASE.md")).read()
        for part in ldb.ddl().split("\n\n"):
            self.assertIn(part, doc, "docs/REPORT_DATABASE.md: the statement differs from site_ontap_live_db.ddl()")


# ---- the portal ------------------------------------------------------------------------------------------------------------
JDOE = "CN=DOE.JANE.Q.1234567890,OU=CONTRACTOR,OU=PKI,O=U.S. Government,C=US"
CN = "DOE.JANE.Q.1234567890"
EXPAND = "NetApp - expand a volume"


def cfg_for(tmp, **env):
    os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "reports"), exist_ok=True)
    with open(os.path.join(tmp, "a.json"), "w") as fh:
        json.dump({"actions": {}}, fh)
    e = {"PORTAL_DATA": os.path.join(tmp, "data"), "PORTAL_REPORTS": os.path.join(tmp, "reports"), "PORTAL_ACTIONS": os.path.join(tmp, "a.json"),
         "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x", "PORTAL_TIME_ZONE": ""}
    e.update(env)
    return sp.Config(e)


def expand_action(texts, ask=True, who=None):
    """the expand template as discovery makes it: its survey's Volume question with the list's current choices"""
    return {"name": "jt_58", "title": EXPAND, "aap": {"type": "job", "name": EXPAND}, "tid": 58, "discovered": True, "who": who,
            "vars": {"ontap_expand_volume": {"kind": "choice", "values": list(texts), "label": "Which volume to grow?", "required": True},
                     "ontap_expand_size": {"kind": "text", "max": 20, "label": "Size", "required": False}},
            "limit_from": "", "approval": False, "sig": "s1", "job_type": {"ask": ask, "default": "run"}}


def fake_portal(actions=None, found=None):
    return types.SimpleNamespace(actions=actions or {}, found=found or {"skipped": [], "no_execute": []})


def live_for(test, db=None, actions=None, found=None, **env):
    tmp = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, tmp, True)
    cfg = cfg_for(tmp, **env)
    db = db or fill()
    n = sp.NetappLive(cfg, sp.Log(None), fake_portal(actions, found), db=nl.Database(lambda: db, mark="?"))
    n.refresh()
    return n, cfg


def newest_texts():
    return payload(0)[1]


class Reader(unittest.TestCase):
    """netapp_live.Database: the newest run, a row per LUN and per NFS volume, worst first; the tab only with data."""

    def test_datastores_first_then_the_rest_each_least_free_first(self):
        m = nl.Database(lambda: fill(), mark="?").read()
        vs = m["volumes"]
        on = [bool(v["ds"]) for v in vs]
        self.assertEqual(on, sorted(on, reverse=True), [(v["name"], v["ds"]) for v in vs])     # every datastore row before the rest
        self.assertIn(False, on)
        for grp in (True, False):
            part = [v for v in vs if bool(v["ds"]) == grp]
            keys = [(-float(v["used"]) / v["size"], v["name"]) for v in part]
            self.assertEqual(keys, sorted(keys), grp)                                          # least free first, ties by name

    def test_a_small_datastore_lun_is_on_the_page(self):
        # 1.127.1 (the user's site): 64 rows "under 50 GB (ontap_volume_min_gb)" left out - every datastore among them
        db = fill()
        db.db.execute("INSERT INTO ontap_live_volume (run_id, row_key, address, cluster, svm, volume, lun, luns, size_b, used_b, aggr, "
                   "aggr_free_b, datastore, ds_kind, offered, why, choice, root, full_size_b, full_used_b, full_src, thick, pt_obj, status) "
                   "SELECT run_id, 'small-1', address, cluster, svm, 'vol_small', '/vol/vol_small/lun0', 1, %d, %d, aggr, aggr_free_b, "
                   "'DS-SMALL', 'VMFS', offered, why, choice, 0, %d, %d, 'datastore', 1, 'p-small', 'ok' FROM ontap_live_volume "
                   "WHERE run_id = (SELECT MAX(run_id) FROM ontap_live_run) AND volume = 'vol_ds03'" % (25 * GB, 23 * GB, 23 * GB, 5 * GB))
        m = nl.Database(lambda: db, mark="?").read()
        v = [x for x in m["volumes"] if x["name"] == "vol_small"]
        self.assertEqual(len(v), 1, [x["name"] for x in m["volumes"]])
        self.assertEqual((v[0]["ds"], v[0]["src"]), ("DS-SMALL", "datastore used"))
        self.assertEqual(m["left_out"], {"roots": 1, "small": 0})

    def test_model(self):
        m = nl.Database(lambda: fill(), mark="?").read()
        names = [v["name"] for v in m["volumes"]]
        self.assertEqual(names[0], "vol_ds03")                                    # critical and soonest full
        self.assertIn("vol_ds01/lun1", names)
        self.assertIn("vol_ds01/lun2", names)                                    # each LUN its own row
        self.assertNotIn("vol0", names)
        self.assertEqual(m["left_out"], {"roots": 1, "small": 0})
        d3 = m["volumes"][0]
        self.assertEqual((d3["src"], d3["full_text"], d3["thick"], d3["ds"]), ("datastore used", "datastore 96% used", True, "DS-SITEA-03"))
        self.assertTrue(d3["offered"])
        self.assertEqual(m["aggrs"][0]["a"], "aggr2_c2n2")
        self.assertEqual(set(m["parts"]), {"snapmirror", "nodes", "disks", "ems", "clusters", "perf"})

    def test_aggregates_by_used_pct_only_fullest_first(self):
        # 1.128.0 (user): the days until a limit were always a guess - an aggregate's status is its used % only (a row
        # an older writer marked critical for its days reads ok at 70 %), fullest first within a status
        T = 1024 ** 4
        rows = [("c1", "aggr_soon", "cluster1", "n1", 10 * T, 7 * T, 50.0, 3.0, 9.0, "", "critical"),
                ("c1", "aggr_86", "cluster1", "n1", 10 * T, int(8.6 * T), 1.0, 99.0, 200.0, "", "warning"),
                ("c1", "aggr_88", "cluster1", "n2", 10 * T, int(8.8 * T), None, None, None, "no point yet", "ok"),
                ("c1", "aggr_95", "cluster1", "n2", 10 * T, int(9.5 * T), 0.0, None, None, "", "critical"),
                ("c1", "aggr_40", "cluster1", "n2", 10 * T, 4 * T, 0.0, None, None, "", "ok")]
        m = nl.model({"opts": {"aggr_warn_pct": 85, "aggr_crit_pct": 90}}, [], rows, [])
        self.assertEqual([(a["a"], a["st"]) for a in m["aggrs"]],
                         [("aggr_95", "critical"), ("aggr_88", "warning"), ("aggr_86", "warning"), ("aggr_soon", "ok"), ("aggr_40", "ok")])

    def test_no_table_no_run_no_tab(self):
        bare = Lite(tables=False)
        self.assertEqual(nl.Database(lambda: bare, mark="?").read(), {"empty": nl.NO_TABLES})
        self.assertFalse(nl.Database(lambda: bare, mark="?").has_data())
        self.assertFalse(nl.Database(lambda: Lite(), mark="?").has_data())
        self.assertTrue(nl.Database(lambda: fill(hours=(0,)), mark="?").has_data())


class Expand(unittest.TestCase):
    """Expand... per LUN or volume: the survey's own current choice (key included) and Check preselected; off with its reason."""

    def model(self, **kw):
        n, _cfg = live_for(self, **kw)
        code, body, _tag = n.answer(CN)
        self.assertEqual(code, 200)
        return json.loads(body)["model"]

    def test_the_button_carries_the_current_choice_and_check(self):
        texts = newest_texts()
        m = self.model(actions={"jt_58": expand_action(texts)})
        self.assertTrue(m["expand"]["on"])
        v = [x for x in m["volumes"] if x["name"] == "vol_ds01/lun2"][0]
        href = v["x"][0]["href"]
        self.assertTrue(href.startswith("/portal/actions/jt_58?"), href)
        q = urllib.parse.parse_qs(href.split("?", 1)[1])
        want = [t for t in texts if "|vol_ds01|/vol/vol_ds01/lun2|" in t][0]
        self.assertEqual(q["ontap_expand_volume"], [want])                       # the exact choice text, key included
        self.assertEqual(q["portal-job-type"], ["check"])
        self.assertEqual(q["portal-expand"], ["ontap_expand_volume"])          # the launch must carry a choice of that question
        dp = [x for x in m["volumes"] if x["name"] == "vol_ds02_dst"][0]
        self.assertEqual(dp["x"], [])
        self.assertIn("Not offered: DP volume", dp["off"])
        bk = [x for x in m["volumes"] if x["name"] == "vol_bk01"][0]           # left out by ontap_expand_exclude: its pattern, no button
        self.assertEqual(bk["x"], [])
        self.assertIn("ontap_expand_exclude: svm_backup:*", bk["off"])

    def test_the_choice_as_the_survey_has_it_now(self):
        texts = newest_texts()
        moved = [t.replace("% free", "% free ") if "vol_ds03" in t else t for t in texts]        # the survey rewritten since (its text changed, its key not)
        m = self.model(actions={"jt_58": expand_action(moved)})
        v = [x for x in m["volumes"] if x["name"] == "vol_ds03"][0]
        q = urllib.parse.parse_qs(v["x"][0]["href"].split("?", 1)[1])
        self.assertEqual(q["ontap_expand_volume"], [[t for t in moved if "vol_ds03" in t][0]])
        gone = self.model(actions={"jt_58": expand_action([t for t in texts if "vol_ds03" not in t])})
        v = [x for x in gone["volumes"] if x["name"] == "vol_ds03"][0]
        self.assertEqual(v["x"], [])
        self.assertIn("not in the job's current list", v["off"])

    def test_p1_the_same_path_made_again_is_not_offered(self):
        texts = newest_texts()
        again = [re.sub(r"\|([0-9a-f-]+)\]$", "|0000aaaa-0000-0000-0000-000000000000]", t) if "|vol_ds03|" in t else t for t in texts]
        m = self.model(actions={"jt_58": expand_action(again)})
        v = [x for x in m["volumes"] if x["name"] == "vol_ds03"][0]
        self.assertEqual(v["x"], [])
        self.assertTrue(v["dis"])
        self.assertEqual(v["off"], "the list changed - wait for the next refresh")

    def test_p2_a_template_fixed_to_run_has_no_expand(self):
        m = self.model(actions={"jt_58": expand_action(newest_texts(), ask=False)})
        v = [x for x in m["volumes"] if x["name"] == "vol_ds03"][0]
        self.assertEqual(v["x"], [])
        self.assertEqual(v["off"], "turn on Prompt on launch for Job type on NetApp - expand a volume")
        self.assertFalse(m["expand"]["on"])
        a = expand_action(newest_texts(), ask=False)
        a["job_type"]["default"] = "check"                                         # fixed to Check: allowed, nothing to ask
        v = [x for x in self.model(actions={"jt_58": a})["volumes"] if x["name"] == "vol_ds03"][0]
        self.assertEqual(len(v["x"]), 1)
        self.assertIn("portal-job-type=check", v["x"][0]["href"])                 # every Expand asks Check

    def test_off_with_its_reason(self):
        m = self.model(found={"skipped": [], "no_execute": [EXPAND]})
        v = [x for x in m["volumes"] if x["name"] == "vol_ds03"][0]
        self.assertTrue(v["dis"])
        self.assertEqual(v["off"], "needs Execute on NetApp - expand a volume")
        m = self.model(actions={"jt_58": expand_action(newest_texts(), who=["SOMEONE.ELSE"])})
        self.assertIn("not on the list of people", m["expand"]["why"])
        m = self.model()
        self.assertIn("needs Execute on NetApp - expand a volume", m["expand"]["why"])

    def test_no_login_and_no_tables(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        n = sp.NetappLive(cfg_for(tmp), sp.Log(None), fake_portal())
        self.assertEqual(json.loads(n.answer(CN)[1])["message"], nl.NO_LOGIN)
        self.assertFalse(n.check_tab())
        n, cfg = live_for(self, db=Lite(tables=False))
        self.assertEqual(json.loads(n.answer(CN)[1])["message"], nl.NO_TABLES)
        self.assertFalse(n.check_tab())
        n, cfg = live_for(self, PORTAL_ADMINS=json.dumps([CN]))
        self.assertTrue(n.check_tab())
        self.assertIn('href="/portal/ops"', sp.shell(cfg, "x", "", CN))
        self.assertNotIn('href="/portal/netapp"', sp.shell(cfg, "x", "", CN))


def expand_controller(post):
    def call(method, path, body=None):
        if method == "GET" and path == "job_templates/58/":
            return 200, {"name": EXPAND, "playbook": "playbooks/ontap_volume_expand.yml"}
        return post(method, path, body)
    return call


class RunDialog(unittest.TestCase):
    """The portal's Run dialog: Job type for a template that asks it at launch, Check preselected by the address; launched with it."""

    def portal(self, action):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        p = sp.Portal(cfg_for(tmp))
        p.aap.ready = ""
        p.found_ready, p.found_at = True, sp.time.time() + 3600
        p.actions = {"jt_58": action}
        return p

    def test_dialog_preselects(self):
        texts = newest_texts()
        p = self.portal(expand_action(texts))
        grant_pages(p.cfg, ["ops"], [CN])
        q = {"ontap_expand_volume": [texts[2]], "portal-job-type": ["check"]}
        h = sp.action_page(p.cfg, p, CN, "jt_58", q, embed=True)
        sel = re.search(r'<option value="([^"]*)" selected>', h)
        self.assertEqual(sp.html.unescape(sel.group(1)), texts[2])
        self.assertIn('name="portal-job-type" value="check" checked', h)
        self.assertNotIn('value="run" checked', h)
        self.assertNotIn("is required", h)
        h = sp.action_page(p.cfg, p, CN, "jt_58", {}, embed=True)
        self.assertIn('value="check" checked', h)                                # 1.129.0: Check otherwise too (Run on purpose)
        self.assertNotIn('value="run" checked', h)
        p.actions["jt_58"]["job_type"] = {"ask": False, "default": "run"}
        self.assertNotIn("portal-job-type", sp.action_page(p.cfg, p, CN, "jt_58", q, embed=True))

    def test_p1_check_asked_of_a_template_now_fixed_to_run_is_refused(self):
        texts = newest_texts()
        a = expand_action(texts, ask=False)
        a["job_type"]["default"] = "check"
        p = self.portal(a)
        q = {"ontap_expand_volume": [texts[0]], "portal-job-type": ["check"]}
        h = sp.action_page(p.cfg, p, CN, "jt_58", q, embed=True)
        self.assertIn('<input type="hidden" name="portal-job-type" value="check">', h)
        self.assertNotIn('id="go" disabled', h)
        p.actions["jt_58"]["job_type"]["default"] = "run"                         # switched to Run before the dialog opened
        h = sp.action_page(p.cfg, p, CN, "jt_58", q, embed=True)
        self.assertIn("can no longer be asked for Check", h)
        self.assertIn('id="go" disabled', h)
        sent = []
        p.same_template = lambda a_: ""
        p.aap.call = expand_controller(lambda m, path, body: (sent.append(body) or (201, {"job": 77})))
        code, out = p.launch(CN, "192.0.2.5", "jt_58", {"ontap_expand_volume": texts[0]}, "s1", "check")
        self.assertEqual(code, 409)
        self.assertIn("can no longer be asked for Check", out["error"])
        self.assertEqual(sent, [])
        p.actions["jt_58"]["job_type"]["default"] = "check"
        self.assertEqual(p.launch(CN, "192.0.2.5", "jt_58", {"ontap_expand_volume": texts[0]}, "s1", "check")[0], 201)
        self.assertNotIn("job_type", sent[-1])                                    # fixed to Check: its own, not sent

    def test_launch_sends_the_job_type(self):
        texts = newest_texts()
        p = self.portal(expand_action(texts))
        sent = []
        p.same_template = lambda a: ""
        p.aap.call = expand_controller(lambda m, path, body: (sent.append((m, path, body)) or (201, {"job": 77, "id": 77})))
        code, out = p.launch(CN, "192.0.2.5", "jt_58", {"ontap_expand_volume": texts[0]}, "s1", "check")
        self.assertEqual(code, 201, out)
        self.assertEqual(sent[-1][2]["job_type"], "check")
        self.assertEqual(sent[-1][2]["extra_vars"], {"ontap_expand_volume": texts[0]})
        self.assertEqual(p.launch(CN, "192.0.2.5", "jt_58", {"ontap_expand_volume": texts[0]}, "s1", "drop")[0], 400)
        p.actions["jt_58"]["job_type"] = {"ask": False, "default": "run"}
        n = len(sent)
        self.assertEqual(p.launch(CN, "192.0.2.5", "jt_58", {"ontap_expand_volume": texts[1]}, "s1", "check")[0], 409)   # Check asked, Run fixed
        self.assertEqual(len(sent), n)
        self.assertEqual(p.launch(CN, "192.0.2.5", "jt_58", {"ontap_expand_volume": texts[1]}, "s1")[0], 201)
        self.assertNotIn("job_type", sent[-1][2])                                # a template that does not ask: never sent


class ExpandGuards(unittest.TestCase):
    """Codex 1.127.0: an Expand launch carries a choice the survey has now (never blank: AAP would use its default, another
    volume); its Check goes to the playbook too (ontap_expand_require_check); a Job type AAP ignored is cancelled at once."""

    def setUp(self):
        self.texts = newest_texts()
        a = expand_action(self.texts)
        a["vars"]["ontap_expand_require_check"] = {"kind": "text", "max": 5, "label": "Portal only - leave empty", "required": False}
        self.p = RunDialog.portal(self, a)
        self.sent = []
        self.answer = (201, {"job": 77, "id": 77})
        self.p.same_template = lambda a_: ""
        self.p.aap.call = expand_controller(lambda m, path, body: (self.sent.append((m, path, body)) or self.answer))

    def launch(self, choice, jt="check", **kw):
        return self.p.launch(CN, "192.0.2.5", "jt_58", dict({"ontap_expand_volume": choice}, **kw), "s1", jt, expand="ontap_expand_volume")

    def test_the_dialog_marks_it_and_never_shows_the_guard(self):
        h = sp.action_page(self.p.cfg, self.p, CN, "jt_58", {"ontap_expand_volume": [self.texts[0]], "portal-job-type": ["check"],
                                                             "portal-expand": ["ontap_expand_volume"]}, embed=True)
        self.assertIn('<input type="hidden" name="portal-expand" value="ontap_expand_volume">', h)
        self.assertNotIn("ontap_expand_require_check", h)
        h = sp.action_page(self.p.cfg, self.p, CN, "jt_58", {"ontap_expand_volume": [self.texts[0]], "portal-expand": ["ontap_expand_size"]}, embed=True)
        self.assertNotIn('name="portal-expand"', h)                              # only a single-select question

    def test_a_blank_or_unknown_choice_is_refused_before_aap(self):
        for bad in ("", self.texts[0].replace("[vol|", "[vol|x"), None):
            code, out = self.launch(bad)
            self.assertEqual(code, 400, bad)
            self.assertIn("not in the job's list now", out["error"])
        self.assertEqual(self.sent, [])

    def test_check_goes_to_the_playbook_too(self):
        code, out = self.launch(self.texts[0], ontap_expand_require_check="")       # the browser's own value: dropped
        self.assertEqual(code, 201, out)
        self.assertEqual(self.sent[-1][2]["extra_vars"], {"ontap_expand_volume": self.texts[0], "ontap_expand_require_check": "true"})
        self.assertEqual(self.launch(self.texts[1], jt="run")[0], 201)               # Run picked in the dialog: no guard
        self.assertNotIn("ontap_expand_require_check", self.sent[-1][2]["extra_vars"])
        del self.p.actions["jt_58"]["vars"]["ontap_expand_require_check"]          # a survey not set up again yet: not sent
        self.assertEqual(self.launch(self.texts[2])[0], 201)
        self.assertNotIn("ontap_expand_require_check", self.sent[-1][2]["extra_vars"])

    def test_no_job_type_or_a_type_the_template_cannot_run_is_refused(self):
        # Neon 1.127.x P1: an Expand launch without its Job type would run as the template's own (Run): refused
        n = len(self.sent)
        code, out = self.launch(self.texts[0], jt=None)
        self.assertEqual(code, 409, out)
        self.assertIn("Job type is fixed to Run", out["error"])
        self.p.actions["jt_58"]["job_type"] = {"ask": False, "default": "run"}          # fixed to Run
        for jt in (None, "check", "run"):
            self.assertEqual(self.launch(self.texts[0], jt=jt)[0], 409, jt)
        self.assertEqual(len(self.sent), n)                                              # nothing reached AAP
        self.p.actions["jt_58"]["job_type"] = {"ask": False, "default": "check"}        # fixed to Check: Check only
        self.assertEqual(self.launch(self.texts[0], jt="run")[0], 409)
        self.assertEqual(self.launch(self.texts[0], jt="check")[0], 201)
        self.assertEqual(self.sent[-1][2]["extra_vars"]["ontap_expand_require_check"], "true")

    def test_a_job_type_aap_ignored_is_cancelled(self):
        self.answer = (201, {"job": 77, "id": 77, "ignored_fields": {"job_type": "check"}})
        code, out = self.launch(self.texts[0])
        self.assertEqual(code, 409)
        self.assertIn("job 77 cancelled", out["error"])
        self.assertEqual(self.sent[-1][:2], ("POST", "jobs/77/cancel/"))


class Page(unittest.TestCase):
    """/portal/netapp and /api/netapp: the frame under the strict CSP (no inline script or style), the answer with an ETag."""

    def test_routes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = cfg_for(tmp)
        p = sp.Portal(cfg)
        p.aap.ready = ""
        sp.sys.stdout = open(os.devnull, "w")
        self.addCleanup(setattr, sp.sys, "stdout", sys.__stdout__)
        db = fill()
        orig = sp.NetappLive.__init__

        def init(self_, c, log, portal=None, db_=None):
            orig(self_, c, log, portal, db=nl.Database(lambda: db, mark="?"))
        sp.NetappLive.__init__ = init
        self.addCleanup(setattr, sp.NetappLive, "__init__", orig)
        srv = sp.PortalServer(("127.0.0.1", 0), sp.make_handler(cfg, p, os.path.join(FILES, "static")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_address[1]

        class _NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self_inner, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(_NoRedir)

        def get(u, h=None):
            hh = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": JDOE}
            hh.update(h or {})
            try:
                with opener.open(urllib.request.Request(base + u, headers=hh), timeout=20) as f:
                    return f.status, f.read().decode(), dict(f.headers)
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode(), dict(e.headers)
        cfg.page_access_enforce = True
        self.assertEqual(get("/netapp")[0], 403)
        grant_pages(cfg, ["ops"], [CN])
        code_r, _, h_r = get("/netapp")
        self.assertEqual(code_r, 302)
        self.assertEqual(h_r.get("Location"), "/portal/ops#netapp")
        code, page, h = get("/ops")
        self.assertEqual(code, 200)
        self.assertIn("script-src 'self';", h["Content-Security-Policy"])
        self.assertNotIn("<script>", page)
        self.assertNotIn(" style=", page)
        self.assertRegex(page, r'<script src="/portal/static/vi-netapp.js\?v=[0-9a-f]{10}" defer></script>')
        self.assertNotIn('<dialog class="dlg" id="dlg"', page)
        for n in ("vi-netapp.js", "vi-netapp.css"):
            code, body, _h = get("/static/" + n)
            self.assertEqual(code, 200, n)
        js = open(os.path.join(FILES, "static", "vi-netapp.js")).read()
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("eval(", js)
        for _ in range(50):
            code, body, h = get("/api/netapp")
            if "model" in json.loads(body):
                break
            sp.time.sleep(0.1)
        self.assertIn("model", json.loads(body))
        self.assertEqual(get("/api/netapp", {"If-None-Match": h["ETag"]})[0], 304)
        self.assertIn('href="/portal/ops"', get("/")[1])                        # Operations -> VI & NetApp tab


def browser():
    for b in ("google-chrome", "chromium", "chromium-browser"):
        if shutil.which(b):
            return shutil.which(b)
    return None


def run_page(path, width, height=900, shot=None):
    args = [browser(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files",
            "--window-size=%d,%d" % (width, height), "--virtual-time-budget=20000"]
    if shot:
        args += ["--screenshot=" + shot]
    else:
        args += ["--dump-dom"]
    return subprocess.run(args + ["file://" + path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=180).stdout


def answer_for(test, **kw):
    n, _cfg = live_for(test, actions={"jt_58": expand_action(newest_texts())}, **kw)
    return json.loads(n.answer(CN)[1])


class Sites(unittest.TestCase):
    """1.127.2: the site filter - ontap_live_site_pattern's first group on the cluster's name, then the SVM's; auto: a
    4-letter, 2-digit prefix; shown from two sites."""

    def m(self, pattern="", clusters=("sita01-c1", "sitb02-c1")):
        vols = [{"c": clusters[0], "svm": "svm_a"}, {"c": clusters[0], "svm": "svm_b"}, {"c": clusters[1], "svm": "svm_c"}, {"c": "other", "svm": "sitc03_svm"}]
        return nl.add_sites({"run": {"opts": {"site_pattern": pattern}}, "volumes": vols, "aggrs": [{"c": clusters[1]}],
                             "parts": {"snapmirror": {"rows": [{"dc": clusters[1], "dst": "svm_c:v"}]}, "nodes": {"rows": [{"cluster": clusters[0]}]},
                                       "clusters": {"rows": [{"name": clusters[0]}]}}})

    def test_auto_on_the_cluster_then_the_svm(self):
        m = self.m()
        self.assertEqual([v["site"] for v in m["volumes"]], ["SITA01", "SITA01", "SITB02", "SITC03"])
        self.assertEqual(m["sites"], [{"site": "SITA01", "n": 2}, {"site": "SITB02", "n": 1}, {"site": "SITC03", "n": 1}])
        self.assertEqual((m["aggrs"][0]["site"], m["parts"]["snapmirror"]["rows"][0]["site"], m["parts"]["nodes"]["rows"][0]["site"],
                          m["parts"]["clusters"]["rows"][0]["site"]), ("SITB02", "SITB02", "SITA01", "SITA01"))

    def test_a_pattern_of_its_own_and_one_site_shows_no_filter(self):
        m = self.m(r"^cl-([a-z]+)-", ("cl-north-01", "cl-south-01"))
        self.assertEqual([x["site"] for x in m["sites"]], ["NORTH", "SOUTH"])
        self.assertEqual(self.m(clusters=("sita01-c1", "sita01-c2"))["sites"][:1], [{"site": "SITA01", "n": 3}])
        one = nl.add_sites({"run": {"opts": {}}, "volumes": [{"c": "sita01-c1", "svm": "s"}], "aggrs": [], "parts": {}})
        self.assertEqual(one["sites"], [])                                                   # one site: no filter
        self.assertEqual(self.m("([bad")["sites"], [])                                       # not a regex: no filter
        self.assertEqual(self.m("^site")["sites"], [])                                       # no group: no filter


SITE_RX = r"^(cluster\d)"           # the fixture's clusters cluster1 and cluster2 as two sites


def site_answer(test):
    """the page's answer as the portal gives it (NetappLive.answer, /api/netapp) with a site pattern that finds two sites -
    Neon 1.127.x P1: never the model's sites added after the answer (that hid the answer dropping them)"""
    return answer_for(test, db=fill(opts=dict(fx.OPTS, site_pattern=SITE_RX)))


class SitesThroughTheAnswer(unittest.TestCase):
    def test_the_answer_carries_the_sites(self):
        a = site_answer(self)
        self.assertEqual(a["model"]["sites"], [{"site": "CLUSTER1", "n": len([v for v in a["model"]["volumes"] if v["site"] == "CLUSTER1"])},
                                               {"site": "CLUSTER2", "n": len([v for v in a["model"]["volumes"] if v["site"] == "CLUSTER2"])}])
        self.assertEqual(answer_for(self)["model"]["sites"], [])                    # the fixture's names: no site found, no filter


@unittest.skipUnless(browser(), "no google-chrome or chromium")
class DialogSubmit(unittest.TestCase):
    """The Run dialog with the Job type, submitted in Chromium (portal.js initRun): Check and Run each reach the launch."""

    def submit(self, pick):
        texts = newest_texts()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        p = sp.Portal(cfg_for(tmp))
        grant_pages(p.cfg, ["ops"], [CN])
        p.actions = {"jt_58": expand_action(texts)}
        frag = sp.action_page(p.cfg, p, CN, "jt_58", {"ontap_expand_volume": [texts[0]], "portal-job-type": ["check"],
                                                      "portal-expand": ["ontap_expand_volume"]}, embed=True)
        html = sp.shell(p.cfg, "x", frag, CN, token="t1", page="x").replace("/portal/static/", "")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for n in ("portal.css", "portal-theme.js", "portal.js"):
            shutil.copy(os.path.join(FILES, "static", n), d)
        open(os.path.join(d, "banner.css"), "w").close()
        with open(os.path.join(d, "t.js"), "w") as fh:
            fh.write("window.__sent=null;window.fetch=function(u,o){if(o&&o.method==='POST')window.__sent=JSON.parse(o.body);"
                     "return Promise.resolve({ok:true,status:201,json:function(){return Promise.resolve({job_id:7,url:'#done'})}})};"
                     "document.addEventListener('DOMContentLoaded',function(){var f=document.getElementById('run');initRun(f);"
                     "var r=f.querySelector('input[name=\"portal-job-type\"][value=\"%s\"]');r.checked=true;r.dispatchEvent(new Event('change'));"
                     "var label=document.getElementById('go').textContent;f.requestSubmit();"
                     "setTimeout(function(){document.getElementById('res').textContent=JSON.stringify({sent:window.__sent,label:label,"
                     "state:document.getElementById('state').textContent})},800)});" % pick)
        html = html.replace('<script src="portal.js" defer></script>', '<script src="portal.js"></script><script src="t.js"></script>')
        html = html.replace("</body>", '<pre id="res"></pre></body>', 1)
        with open(os.path.join(d, "p.html"), "w") as fh:
            fh.write(html)
        out = run_page(os.path.join(d, "p.html"), 1280)
        m = re.search(r'<pre id="res">(.*?)</pre>', out, re.S)
        self.assertIsNotNone(m, out[-600:])
        return json.loads(sp.html.unescape(m.group(1))), texts

    def test_check_and_run_launch(self):
        r, texts = self.submit("check")
        self.assertEqual(r["sent"]["job_type"], "check", r)
        self.assertEqual(r["sent"]["expand"], "ontap_expand_volume")
        self.assertEqual(r["sent"]["vars"], {"ontap_expand_volume": texts[0], "ontap_expand_size": ""})
        self.assertEqual(r["label"], "Launch as Check")
        r, _t = self.submit("run")
        self.assertEqual(r["sent"]["job_type"], "run", r)
        self.assertEqual(r["label"], "Launch job")


class UnknownUsageStaysUnknownTest(unittest.TestCase):
    """1.157.0 A6: NULL / unread usage in DB writer and netapp_live stays unknown, never 0% / ok."""

    def test_null_usage_stays_unknown_in_db_and_model(self):
        # 1. site_ontap_live_db DDL allows NULL on used_b / full_used_b
        ddl = ldb.ddl()
        self.assertIn("used_b BIGINT NULL", ddl)
        self.assertIn("full_used_b BIGINT NULL", ddl)

        # 2. Full DB write -> rate_all -> netapp_live.read -> netapp_live.model preserves NULL & "unknown"
        conn = Lite()
        now = fx.at(0)
        p, _t = payload(0.0, new=False, health=False, perf=False)
        # Inject an aggregate and volume whose usage was NOT read (used=None)
        p["aggrs"] = [dict(p["aggrs"][0], name="aggr_unk", used=None)]
        p["volumes"] = [dict(p["volumes"][0], volume="vol_unk", lun="", used=None, full_used=None, full_source="unknown", expand_ok=False)]
        rid, _v, _a, _pts, _parts = ldb.write(conn, now, 9999, 58, p, "NetApp - expand a volume", "ontap_expand_volume", fx.OPTS)
        ldb.rate_all(conn, now, rid, fx.OPTS)
        conn.commit()

        cur = conn.cursor()
        cur.execute("SELECT used_b, status FROM ontap_live_aggr WHERE aggr = ?", ("aggr_unk",))
        ag_u, ag_st = cur.fetchone()
        self.assertIsNone(ag_u)
        self.assertEqual(ag_st, "unknown")
        cur.execute("SELECT used_b, full_used_b, status FROM ontap_live_volume WHERE volume = ?", ("vol_unk",))
        v_u, v_fu, v_st = cur.fetchone()
        self.assertIsNone(v_u)
        self.assertIsNone(v_fu)
        self.assertEqual(v_st, "unknown")

        m = nl.Database(lambda: conn, mark="?").read()
        ag_m = next(a for a in m["aggrs"] if a["a"] == "aggr_unk")
        self.assertIsNone(ag_m["pct"])
        self.assertEqual(ag_m["st"], "unknown")
        vol_m = next(v for v in m["volumes"] if v["v"] == "vol_unk")
        self.assertIsNone(vol_m["pct"])
        self.assertEqual(vol_m["st"], "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=1)
