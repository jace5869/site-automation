#!/usr/bin/env python3
"""1.208.1: Expand on volume, LUN, datastore and aggregate sheets opens the form with that item selected, in a real browser."""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_vi_glance_1890 as glance     # noqa: E402  (its portal stand-in and sample page)

rf = glance.rf
HREF = "/portal/actions/netapp_expand?choice="


def sample():
    doc = glance.load_base_sample()
    na = doc["netapp"]
    doc["me"]["links"] = ["expand"]
    san, nfs = na["volumes"][:2]
    names = ("q_sql/lun_data_with_a_rather_long_name_0001", "q_sql/lun_logs_with_a_rather_long_name_0002")
    luns = [dict(id="%s:%s" % (san["id"], n), name=n, path="/vol/%s/%s" % (san["name"], n), state="online", sev="ok", size_text="2 TB")
            for n in names]
    luns[0]["expand_href"] = HREF + "lun1"
    luns[1]["expand_why"] = "not in the newest volume list - run NetApp - refresh volume list"
    san.update(svm="svm1", lun_rows=luns, expand_options=[dict(label=names[0], sub="datastore DS-SITEA-SQL01", href=HREF + "lun1")])
    # Same volume and LUN names on a FlexGroup whose second aggregate is the one we open.
    flex = dict(san, id="flex", svm="svm2", aggr_id="a2", aggr_ids=["a2", na["aggregates"][0]["id"]],
                lun_rows=[dict(luns[0], id="flex:lun1", expand_href=HREF + "flex")], expand_href=HREF + "flex")
    del flex["expand_options"]
    na["volumes"].append(flex)
    nfs["expand_href"] = HREF + "nfs"
    na["aggregates"][0]["expand_blocked"], na["aggregates"][1]["expand_blocked"] = False, True
    stores = doc["datastores"]
    stores[0]["expand_href"] = HREF + "ds"
    stores[1]["expand_why"] = "no NetApp volume found behind it"
    return doc


class ExpandBrowserTests(unittest.TestCase):
    _start_server = glance.ViGlanceChromeTests._start_server

    def test_expand_opens_with_the_item_selected(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        doc = sample()
        na, stores = doc["netapp"], doc["datastores"]
        base, _tmp = self._start_server({"doc": doc, "fail_ops": False, "got_304": False, "actions": [], "cn": glance.ADMIN_CN})
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        shots = os.environ.get("EXPAND_SHOTS", "")

        def sheet(path, width):
            cdp.set_viewport(width, 900)
            cdp.go("about:blank")
            cdp.go(base + "/portal/ops?freeze=1#" + path)
            self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-sheet:not([hidden]) h2')", timeout=15), path)

        def hrefs(sel):
            return cdp.js("Array.from(document.querySelectorAll('.gl-sheet " + sel + "')).map(a => a.getAttribute('href'))")

        def shot(name, width):
            wide = cdp.js("Array.from(document.querySelectorAll('.gl-sheet, .gl-sheet table, .gl-sheet .gl-menu, html'))"
                          ".filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 1).map(n => n.tagName + '.' + n.className)")
            self.assertFalse(wide, "%s %d: %s" % (name, width, wide))
            off = cdp.js("Array.from(document.querySelectorAll('.gl-sheet .gl-menu:not([hidden])')).some(m => { var r = m.getBoundingClientRect();"
                         " return r.left < 0 || r.right > innerWidth + 1; })")
            self.assertFalse(off, "%s %d: the pick list leaves the window" % (name, width))
            if shots:
                time.sleep(0.4)
                cdp.screenshot(os.path.join(shots, "%s-%d.png" % (name, width)))

        for width in (1280, 800):
            # two LUNs: a pick list, one link per LUN row, a plain word where a LUN is not offered
            sheet("netapp/vol/" + na["volumes"][0]["id"], width)
            self.assertEqual(hrefs("a[data-expand-link]"), [HREF + "lun1"])
            self.assertIn("Not offered", cdp.js("document.querySelector('.gl-sheet table.hx-luns').innerText"))
            cdp.js("document.querySelector('.gl-sheet [data-expand-menu]').click()")
            self.assertEqual(hrefs(".gl-menu a"), [HREF + "lun1"])
            shot("volume-luns", width)
            # one entry: straight to the form
            sheet("netapp/vol/" + na["volumes"][1]["id"], width)
            self.assertEqual(hrefs("a[data-expand-link]"), [HREF + "nfs"])
            sheet("vmware/ds/" + stores[0]["id"], width)
            self.assertEqual(hrefs("a[data-expand-link]"), [HREF + "ds"])
            self.assertIn("Expand datastore", cdp.js("document.querySelector('.gl-sheet a[data-expand-link]').innerText"))
            shot("datastore", width)
            # nothing exact: the reason, and no link to an empty form
            sheet("vmware/ds/" + stores[1]["id"], width)
            self.assertEqual(hrefs("a[data-expand-link]"), [])
            self.assertIn("Expand not offered: no NetApp volume found behind it", cdp.js("document.querySelector('.gl-sheet').innerText"))
            shot("datastore-why", width)
            # an aggregate: its volumes and LUNs to pick from
            sheet("netapp/aggr/" + na["aggregates"][0]["id"], width)
            self.assertEqual(hrefs("a[data-expand-link]"), [])
            cdp.js("document.querySelector('.gl-sheet [data-expand-menu]').click()")
            san = na["volumes"][0]
            labels = cdp.js("Array.from(document.querySelectorAll('.gl-sheet .gl-menu a span'), n => n.textContent)")
            suffix = " / " + san["name"] + " · " + san["lun_rows"][0]["name"]
            self.assertEqual(len(labels), 2)
            self.assertEqual(dict(zip(labels, hrefs(".gl-menu a"))), {"svm1" + suffix: HREF + "lun1", "svm2" + suffix: HREF + "flex"})
            self.assertFalse(cdp.js("""!!document.querySelector('[aria-label="Replication"] a[data-expand-link]')"""))
            shot("aggregate", width)
            sheet("netapp/aggr/" + na["aggregates"][1]["id"], width)
            self.assertIn("the aggregate is over its limit", cdp.js("document.querySelector('.gl-sheet').innerText"))

        doc["me"]["links"] = []
        for aggr in na["aggregates"][:2]:
            sheet("netapp/aggr/" + aggr["id"], 1280)
            self.assertFalse(cdp.js("""!!document.querySelector('.gl-sheet :is([data-expand-menu], [data-expand-link], .gl-expand-why)')"""))


if __name__ == "__main__":
    unittest.main()
