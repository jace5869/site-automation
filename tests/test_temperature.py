"""Temperature report groups, SVG dots and table sorting."""
import json
import re
import subprocess
import shutil
import unittest

import test_report_history as web
import ontap_filters as of
import vmware_health_filters as hf


def temperature(hosts):
    report = hf.vm_health_report({"hosts": hosts})
    return next(s for s in report["sections"] if s["title"] == "Temperature")


def host(name, dc, state="green", cluster="cluster1"):
    return dict(name=name, datacenter=dc, cluster=cluster,
                temp_sensors=[dict(name="CPU", celsius=40, state=state)])


def render(table):
    return web.WebColumns().render("atlas", _report=dict(web.REPORT, sections=[table]))


def dots(*records):
    members = [(r["node"], [of._sensor(r, 5)]) for r in records]
    page = render(of._temp.section({"Controllers": members}, ontap=True))
    return re.findall(r'<circle class="d (\w+)" cx="([^"]+)"[^>]*><title>(.*?)</title>', page)


class Temperature(unittest.TestCase):
    def test_literal_cluster_matches_qualified_name(self):
        table = temperature([host("esx01", "SITEA", "red"), host("esx02", "SITEB"),
                             host("esx03", "SITEA", cluster="SITEA / cluster1")])
        self.assertEqual(len({t["head"]["name"] for t in table["row_tags"]}), 3)
        self.assertEqual([r[1:3] for r in table["rows"]], [["esx01", "Critical"], ["esx02", "OK"], ["esx03", "OK"]])

    def test_missing_sensor_name(self):
        table = temperature([dict(name="esx01", temp_sensors=[dict(state="red", celsius=None)])])
        self.assertEqual(table["rows"][0][2:], ["Critical", "unnamed sensor", "?"])

    def test_missing_host_name(self):
        table = temperature([dict(temp_sensors=[dict(name="CPU", state="red", celsius=70)])])
        self.assertEqual(table["rows"][0][1:3], ["unnamed host", "Critical"])

    def test_failed_without_limit(self):
        # 1.178.0 gate: no critical limit = no place on the % strip; a "no limit" chip counts it instead
        failed = dict(node="n1", name="CPU", state="failed", units="C", value=56)
        page = render(of._temp.section({"Controllers": [("n1", [of._sensor(failed, 5)]),
                                                        ("n2", [of._sensor(dict(failed, node="n2", state="normal", value=40, crit_high=80), 5)])]}, ontap=True))
        strip = re.findall(r'<circle class="d (\w+)"', page)
        self.assertEqual(strip, ["ok"])
        self.assertIn("1 no limit", page)

    def test_failed_painted_last_at_same_percentage(self):
        probe = dict(node="n1", name="CPU", state="failed", units="C", value=40, crit_high=80)
        first, last = dots(probe, dict(probe, node="n2", state="normal"))
        self.assertEqual(first[1], last[1])
        self.assertEqual([first[0], last[0]], ["ok", "critical"])

    def test_host_sort_starts_ascending_within_groups(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("no node here")
        with open(web.SCRIPT) as f:
            js = f.read()
        keys = js[js.index("var NUM="):js.index("window.siteReport=")]
        handler = js[js.index("theadBtns.forEach"):js.index("var tools=", js.index("theadBtns.forEach"))]
        fixture = """
function run(names){
  var groups=[{head:{}},{head:{}}], grouped=true, tb={}, capApply=()=>{};
  var rows=names.map((name,i)=>({_group:groups[i>>1],classList:{contains:()=>false},
                                cells:[{getAttribute:()=>null,textContent:name}]}));
  var body={rows,appendChild(){}}, direction=null, click;
  var th={cellIndex:0,addEventListener(){},getAttribute:()=>direction,removeAttribute(){},
          setAttribute:(k,v)=>direction=v,querySelector:()=>null};
  var theadCells=[th],theadBtns=[{parentNode:th,addEventListener:(k,f)=>click=f,querySelector:()=>({})}];
""" + handler + """
  function order(){click();return [direction,groups.map(g=>g.rows.map(r=>r.cells[0].textContent))]}
  return [order(),order()]
}
console.log(JSON.stringify(run(JSON.parse(process.argv[1]))))
"""
        for names in (["03", "04", "01", "02"], ["01", "02", "03", "04"], ["04", "03", "02", "01"]):
            hosts = ["esx" + n for n in names]
            result = subprocess.run([node, "-e", keys + fixture, json.dumps(hosts)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            groups = [sorted(hosts[:2]), sorted(hosts[2:])]
            self.assertEqual(json.loads(result.stdout), [["ascending", groups], ["descending", [g[::-1] for g in groups]]])


if __name__ == "__main__":
    unittest.main()
