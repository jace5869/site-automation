#!/usr/bin/env python3
"""1.190.0: exercise read-only handlers without opening sockets."""
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import yaml
import test_page_access_1680 as fixture
import finding_filters
import host_sheet
import site_ontap_expand
import snapshots_page
import to_fix
import vmware_cert_filters

sp = fixture.sp
PERSON = fixture.PERSON


class Routes(unittest.TestCase):
    http = fixture.PageAccess.http
    seed_pages = fixture.PageAccess.seed_pages
    head_status = fixture.PageAccess.head_status

    def setUp(self):
        fixture.PageAccess.setUp(self)
        self.seed_pages({})
        self.cfg.inventory = "SITEA"
        self.aap = self.portal.aap
        self.aap.inv_id = 1
        self.aap.listing = dict(at=time.time(), hosts=["app%02d" % i for i in range(10)],
                                win={"app01"}, groups={"Windows": ["app01"]})

    def test_exact_host_and_hidden_cards(self):
        for name in ("app", "app11", "..%2Fapp01"):
            code, text, _ = self.http("/api/host/" + name, PERSON)
            self.assertEqual(code, 404)
            self.assertEqual(set(json.loads(text)), {"error", "code"})
        doc = json.loads(self.http("/api/host/app01", PERSON)[1])
        self.assertEqual(doc["os"], "Windows")
        self.assertEqual([x["key"] for x in doc["cards"]], ["jobs"])
        self.assertEqual(doc["next"], [])

    def test_find_inventory_gate(self):
        code, text, _ = self.http("/api/find?q=app", PERSON)
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(text)["hosts"]), 8)
        self.assertEqual(json.loads(text)["more"], {"hosts": 2})
        self.assertEqual(self.http("/api/find?q=a", PERSON)[0], 400)
        self.cfg.readers = ["READER"]
        with patch.object(self.cfg, "template_member", return_value=True), patch.object(self.portal, "may_use", return_value=True), \
                patch.object(self.aap, "host_search") as search:
            self.assertEqual(self.http("/api/hosts?q=app", "LIMITED")[0], 403)
            self.assertEqual(self.http("/api/host/app01", "LIMITED")[0], 403)
            code, text, _ = self.http("/api/find?q=app", "LIMITED")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(text)["hosts"], [])
            self.assertNotIn("app01", text)
            search.assert_not_called()

    def test_only_get_and_head_never_launch(self):
        with patch.object(self.portal, "launch") as launch, patch.object(self.aap, "call", return_value=(200, {"results": [], "count": 0})) as call:
            for path in ("/api/find?q=app", "/api/tofix", "/api/jobs/scheduled", "/api/host/app01"):
                code, text, headers = self.http(path, PERSON)
                self.assertEqual(code, 200, text)
                self.assertIn("Cache-Control: no-store", headers)
                self.assertEqual(self.head_status(path, PERSON), 200)
                code, text, _ = self.http(path, PERSON, body={})
                self.assertEqual(code, 405)
                self.assertEqual(set(json.loads(text)), {"error", "code"})
            self.assertTrue(all(c.args[0] == "GET" for c in call.call_args_list))
            launch.assert_not_called()

    def test_snapshot_filter(self):
        for query in ("cluster=A", "cluster=A&volume=..", "cluster=A&volume=vol%2F1", "cluster=A&cluster=B&volume=vol"):
            self.assertRaises(ValueError, snapshots_page.filters, query)
        q = "cluster=A&volume=vol"
        rows = [dict(cluster="A", volume="vol"), dict(cluster="B", volume="vol"), dict(cluster="A", volume="vol1")]
        self.assertEqual(snapshots_page.filtered({"rows": rows}, snapshots_page.filters(q))["rows"], rows[:1])
        self.assertEqual(self.http("/api/ops/snapshots?" + q, PERSON)[0], 403)

    def test_volume_links_only_for_one_visible_choice(self):
        choice = dict(c="A", svm="svm", v="vol", x=[{"href": "/portal/actions/expand?choice=a"}])
        volume = dict(cluster="A", svm="svm", name="vol")
        for shown, allowed in [([choice], True), ([choice, dict(choice, x=[])], False),
                               ([dict(choice, c="B")], False), ([dict(choice, svm="other")], False)]:
            cause = dict(chain={"vols": [volume]}, links=["expand", "snapshots"])
            doc = dict(causes=[cause], netapp={"volumes": [volume.copy()]}, me={"links": ["expand"]})
            host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
            self.assertEqual("expand_href" in cause, allowed)
            self.assertEqual("expand_href" in doc["netapp"]["volumes"][0], allowed)
            self.assertEqual(cause["snapshots_href"], "/portal/ops/snapshots?cluster=A&volume=vol")

    def expand_doc(self, entries, **over):
        """One LUN volume with two LUNs, one NFS volume, one datastore on each and one on neither."""
        row = lambda **k: dict(c="A", svm="svm", x=[], ds="", **k)
        shown = [row(v=v, lun=lun) for v, lun in entries]
        for i, e in enumerate(shown):
            e.update(x=[{"href": "/portal/actions/expand?choice=%d" % i}], ds="ds_" + (e["lun"] or e["v"]))
        vol = lambda name, *luns: dict(id=name, cluster="A", svm="svm", name=name, aggr_id="a1", stale=False,
                                       lun_rows=[dict(name=n) for n in luns])
        ds = lambda name, vol_id, lun="": dict(id=name, name=name, vol_id=vol_id, backed_by=dict(
            matched=bool(vol_id), cluster="A", svm="svm", volume=vol_id, lun=lun))
        doc = dict(me={"links": ["expand"]}, netapp=dict(aggregates=[dict(id="a1", name="aggr1")],
                   volumes=[vol("san", "q1/lun0", "q2/lun0"), vol("nfs")]),
                   datastores=[ds("ds_san", "san", "q2/lun0"), ds("ds_nfs", "nfs"), ds("ds_local", "")],
                   causes=[dict(obj_kind=k, obj_id=i, links=["expand"], chain={"vols": [dict(cluster="A", svm="svm", name=n) for n in v]})
                           for k, i, v in (("ds", "ds_san", ["san"]), ("vol", "san", ["san"]), ("aggr", "a1", ["san", "nfs"]))])
        doc.update(over)
        return doc, shown

    ALL = [("san", "/vol/san/q1/lun0"), ("san", "/vol/san/q2/lun0"), ("nfs", "")]

    def test_expand_link_for_volume_lun_and_datastore(self):
        doc, shown = self.expand_doc(self.ALL)
        host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
        href = lambda n: "/portal/actions/expand?choice=%d" % n
        san, nfs = doc["netapp"]["volumes"]
        self.assertEqual([l["expand_href"] for l in san["lun_rows"]], [href(0), href(1)])
        self.assertNotIn("expand_href", san)                       # two LUNs: the person picks
        self.assertEqual([(o["label"], o["href"]) for o in san["expand_options"]], [("q1/lun0", href(0)), ("q2/lun0", href(1))])
        self.assertEqual(nfs["expand_href"], href(2))
        ds_san, ds_nfs, ds_local = doc["datastores"]
        self.assertEqual((ds_san["expand_href"], ds_nfs["expand_href"]), (href(1), href(2)))
        self.assertIn("no NetApp volume", ds_local["expand_why"])
        c_ds, c_vol, c_aggr = doc["causes"]
        self.assertEqual(c_ds["expand_href"], href(1))
        self.assertEqual(len(c_vol["expand_options"]), 2)
        self.assertEqual(len(c_aggr["expand_options"]), 3)

    def test_expand_uses_only_live_luns(self):
        for names, field in ((["q1/lun0", "q2/lun0"], "expand_options"), (["q1/lun0"], "expand_href"),
                             (["q2/lun0"], "expand_why")):
            with self.subTest(names=names):
                doc, shown = self.expand_doc(self.ALL[:1] + [("san", "old/lun0")])
                san = doc["netapp"]["volumes"][0]
                san["lun_rows"] = [dict(name=n) for n in names]
                doc["causes"][2]["chain"]["vols"].pop()
                host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
                for row in (san, doc["causes"][1], doc["causes"][2]):
                    self.assertEqual({"expand_href", "expand_options", "expand_why"} & set(row), {field})
                    self.assertEqual(row[field], san[field])
                    self.assertNotIn("choice=1", str(row[field]))
                if field == "expand_options":
                    self.assertEqual([o["label"] for o in san[field]], ["q1/lun0"])

    def test_expand_aggregate_distinguishes_same_lun(self):
        doc, shown = self.expand_doc([("san", "q1/lun0")] * 2)
        san, other = doc["netapp"]["volumes"]
        other.update(name="san", svm="svm1", lun_rows=[dict(name="q1/lun0")])
        shown[1]["svm"] = "svm1"
        cause = doc["causes"][2]
        cause["chain"]["vols"][1].update(name="san", svm="svm1")
        host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
        self.assertEqual([o["label"] for o in cause["expand_options"]], ["svm / san · q1/lun0", "svm1 / san · q1/lun0"])
        doc, shown = self.expand_doc([("san", "q1/lun0")] * 2)
        host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
        self.assertIn("expand_why", doc["causes"][2])

    def test_expand_missing_fields(self):
        host_sheet.volume_links(dict(netapp=None, me=None, causes=[{}, dict(chain=None, links=None)]), None, "/")
        doc, shown = self.expand_doc(self.ALL)
        doc["netapp"]["aggregates"].extend([dict(expand_blocked=True), dict(id=None, expand_blocked=True)])
        doc["causes"].extend([dict(links=["expand"]), dict(chain=dict(vols=None), links=["expand"])])
        del doc["netapp"]["volumes"][0]["id"]
        del doc["datastores"][0]["vol_id"]
        shown[0]["x"] = [{}]
        shown[2]["x"] = [dict(href=None)]
        host_sheet.volume_links(doc, {"volumes": shown}, "/")
        for row in (doc["datastores"][0], doc["netapp"]["volumes"][1], *doc["causes"][:2], *doc["causes"][-2:]):
            self.assertIn("expand_why", row)
        self.assertEqual(len(doc["causes"][2]["expand_options"]), 1)

    def test_expand_missing_identity_or_blocked(self):
        for change in (dict(cluster=None), dict(svm=""), dict(expand_blocked=True), dict(aggr_ids=["a1", "full"])):
            doc, shown = self.expand_doc(self.ALL)
            san = doc["netapp"]["volumes"][0]
            san.update(change)
            doc["netapp"]["aggregates"].append(dict(id="full", expand_blocked=True))
            for entry in shown[:2]:
                entry.update(c=san["cluster"], svm=san["svm"])
            host_sheet.volume_links(doc, {"volumes": shown}, "/")
            for row in [san, doc["datastores"][0]] + doc["causes"][:2] + san["lun_rows"]:
                self.assertNotIn("None%", row["expand_why"])
                self.assertFalse({"expand_href", "expand_options"} & set(row))

    def test_expand_says_why_and_never_guesses(self):
        doc, shown = self.expand_doc(self.ALL[:1])                 # the datastore's own LUN is not in the list
        host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
        self.assertNotIn("expand_href", doc["datastores"][0])
        self.assertIn("newest volume list", doc["datastores"][0]["expand_why"])
        self.assertIn("newest volume list", doc["netapp"]["volumes"][1]["expand_why"])
        for change, why in ((dict(stale=True), "old"), (dict(aggr_id="full"), "aggr9 is over the 90% limit")):
            doc, shown = self.expand_doc(self.ALL)
            doc["netapp"]["aggregates"].append(dict(id="full", name="aggr9", expand_blocked=True, expand_max_pct=90))
            doc["netapp"]["volumes"][0].update(change)
            host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
            self.assertEqual(doc["causes"][2]["expand_href"], "/portal/actions/expand?choice=2")   # only the volume that may grow
            for row in [doc["netapp"]["volumes"][0], doc["datastores"][0]] + doc["causes"][:2] + doc["netapp"]["volumes"][0]["lun_rows"]:
                self.assertIn(why, row["expand_why"])
                self.assertFalse({"expand_href", "expand_options"} & set(row))
        doc, shown = self.expand_doc(self.ALL)                     # a stale volume without its SVM name must not break the page
        doc["netapp"]["volumes"][0].update(stale=True, svm="")
        host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
        self.assertIn("missing", doc["datastores"][0]["expand_why"])
        for me in (None, {}, {"links": None}, {"links": []}):
            doc, shown = self.expand_doc(self.ALL, me=me)   # even when the cause lists Expand
            host_sheet.volume_links(doc, {"volumes": shown}, "/portal/")
            self.assertNotIn("expand_", json.dumps(doc))

    def test_real_expand_choice(self):
        text = site_ontap_expand.choice_text(dict(cluster="SITEA", address="sitea", svm="svm", volume="vol",
                                                  size=1 << 30, used=1 << 29, uuid="abc"))
        a = self.portal.actions["example"]
        a["vars"]["choice"].update(values=[text], default=None)
        q = dict(cluster=["sitea"], svm=["svm"], volume=["vol"])
        result = host_sheet.expand_query(a, q, sp.choice_ids)
        self.assertEqual(result["choice"], [text])
        self.assertEqual(result[sp.NETAPP_JOB_TYPE], ["check"])
        self.assertFalse(self.portal.check("example", {"choice": text})[1])
        self.assertTrue(self.portal.check("example", {"choice": "vol"})[1])
        for k in q:
            self.assertIsNone(host_sheet.expand_query(a, dict(q, **{k: ["wrong"]}), sp.choice_ids))
        self.assertEqual(self.http("/actions/example?cluster=sitea&svm=svm&volume=vol", "DEFAULT")[0], 403)
        self.seed_pages({"ops": {"View": {"group": [], "person": ["DEFAULT"]}}})
        self.assertEqual(self.http("/actions/example?cluster=other&svm=svm&volume=vol", "DEFAULT")[0], 400)
        with patch.object(self.portal, "launch") as launch:
            code, page, _ = self.http("/actions/example?cluster=sitea&svm=svm&volume=vol", "DEFAULT")
            self.assertEqual(code, 200)
            self.assertIn(text, page)
            launch.assert_not_called()

    def test_failed_job_opens_only_a_granted_troubleshoot_form(self):
        a = self.portal.actions["example"]
        a["title"] = "Disk check"
        self.portal.actions["jt_3"] = dict(a, name="jt_3", tid=3, aap={"type": "job", "name": "Troubleshoot"},
            limit_from="portal_limit", vars={"portal_limit": {"kind": "hosts"}, "ts_area": {"values": ["disk"]}})
        self.portal.log.add(dict(event="launch", job_id=11, user="DEFAULT", action="example", limit="app01"))
        result = (200, {"results": [{"id": 11, "type": "workflow_job", "status": "failed"}]})
        with patch.object(self.aap, "call", side_effect=[result, (200, {}), result, (200, {})]), patch.object(self.portal, "launch") as launch:
            href = self.portal.job(11, cn="DEFAULT")[1]["troubleshoot"]
            self.assertEqual(parse_qs(urlsplit(href).query), {"portal_limit": ["app01"], "ts_area": ["disk"]})
            del self.portal.actions["jt_3"]
            self.assertEqual(self.portal.job(11, cn="DEFAULT")[1]["troubleshoot"], "")
            launch.assert_not_called()

    def test_real_vmware_pick(self):
        text, = vmware_cert_filters.vmware_cert_pick_choices([dict(vcenter="vc01", kind="host", name="app01",
                                                                    cluster="SITEA", expires="2027-01-03")])["choices"]
        a = self.portal.actions["example"]
        a["aap"]["name"] = to_fix.RENEW["cert_vmware"]
        a["vars"] = {"vmware_cert_request_for": dict(kind="multichoice", values=[text], required=True)}
        b, = to_fix.targeted(self.cfg.path, {"example": a}, a["aap"]["name"], "app01")
        values = parse_qs(urlsplit(b["href"]).query)
        self.assertEqual(values["vmware_cert_request_for"], [text])
        self.assertFalse(self.portal.check("example", values)[1])
        self.assertFalse(to_fix.targeted(self.cfg.path, {"example": a}, a["aap"]["name"], "app02"))

    def test_renew_opens_only_the_granted_form(self):
        template = to_fix.RENEW["cert_linux"]
        self.portal.cert_links["cert_linux"] = template
        a = self.portal.actions["example"]
        a.update(limit_from="portal_limit", vars={"portal_limit": {"kind": "hosts"}})
        a["aap"]["name"] = template
        uri = "/actions/cert_linux?target=app01"
        with patch.object(self.portal, "launch") as launch:
            code, _, headers = self.http(uri, "DEFAULT")
            self.assertEqual(code, 302)
            self.assertIn("Location: " + self.cfg.path + "actions/example?portal_limit=app01", headers)
            self.assertEqual(self.http(uri, PERSON)[0], 404)
            self.assertEqual(self.http(uri + "&target=app02", "DEFAULT")[0], 400)
            self.assertEqual(self.http("/actions/cert_linux?target=all", "DEFAULT")[0], 404)
            self.assertEqual(self.http(uri, "DEFAULT", body={})[0], 405)
            launch.assert_not_called()

    def test_renewal_rules_and_troubleshoot(self):
        actions = yaml.safe_load(Path(sp.__file__).with_name("actions.yml").read_text())["actions"]
        for os, fid in [("linux", "cert:/path"), ("windows", "certs:" + "A" * 40)]:
            for manual in (True, False):
                e, = finding_filters.health_entries(dict(id=fid, note="Renewed by hand: product" if manual else ""), "app01", os)
                links = finding_filters.finding_buttons(e, actions, "https://corp.example.mil/portal", 12)
                self.assertEqual([b["action"] for b in links if b["label"] == "Renew"], [] if manual else ["cert_" + os])
        ts = dict(name="jt_3", aap=dict(name="Troubleshoot"), limit_from="portal_limit",
                  vars={"portal_limit": {"kind": "hosts"}, "ts_area": {"values": ["disk", "overview"]}})
        b, = to_fix.targeted(self.cfg.path, {"jt_3": ts}, "Troubleshoot", "app01", "disk")
        self.assertEqual(parse_qs(urlsplit(b["href"]).query), {"portal_limit": ["app01"], "ts_area": ["disk"]})
        self.assertTrue(b["href"].startswith(self.cfg.path + "actions/"))
        self.assertFalse(to_fix.targeted(self.cfg.path, {}, "Troubleshoot", "app01"))


if __name__ == "__main__":
    unittest.main()
