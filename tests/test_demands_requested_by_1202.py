#!/usr/bin/env python3
"""1.202.0: requester, requested date and optional ServiceNow EA lead."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import sqlite3
import unittest
from unittest.mock import patch

import yaml

import test_demands_store as store_tests
import test_servicenow_demand_sync as sync_tests

sync = sync_tests.sync_mod
NUM = "DMNDN0001234"
OTHER = "DMNDN0001235"
ME = "DOE.JANE.Q.1234567890"


def column(display="", raw=None):
    return {"display_value": display, "value": display if raw is None else raw}


def record(number=NUM, **fields):
    row = sync_tests.TestServiceNowDemandSync._make_sn_row(None, number)
    row.update(requested_by=column(), due_date=column())
    row.update(fields)
    return row


class RequestedBy(unittest.TestCase):
    def test_role_settings_reach_the_module(self):
        role = Path(sync_tests.ROOT) / "roles" / "servicenow"
        defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
        tasks = yaml.safe_load((role / "tasks/demand_sync.yml").read_text())
        args = next(t["site_servicenow_demand_sync"] for t in tasks if "site_servicenow_demand_sync" in t)
        for key, default in (("requested_by_fields", ["submitter", "requested_by", "opened_by"]), ("ea_lead_field", "")):
            self.assertEqual(defaults["demands_sn_" + key], default)
            self.assertEqual(args[key], "{{ demands_sn_" + key + " }}")

    def test_submitter_then_legacy_requester(self):
        row = record(submitter=column("Jane Doe", "u1"), requested_by=column("J. Chen", "u2"))
        self.assertEqual(sync._parse_sn_row(row)["requested_by"], "Jane Doe")
        del row["submitter"]
        self.assertEqual(sync._parse_sn_row(row)["requested_by"], "J. Chen")
        self.assertEqual(sync._parse_sn_row(row)["due_date"], "")

    def test_date_only_fills_empty_due(self):
        row = record(submitter=column("Jane Doe", "u1"), requested_by=column("2027-01-21"))
        parsed = sync._parse_sn_row(row)
        self.assertEqual((parsed["requested_by"], parsed["due_date"]), ("Jane Doe", "2027-01-21"))
        row["due_date"] = column("2027-01-15")
        self.assertEqual(sync._parse_sn_row(row)["due_date"], "2027-01-15")

    def test_display_and_internal_dates_are_never_people(self):
        for date in (column("2027-01-21 12:31:45"), column("2027-01-21T12:31:45Z"),
                     column("01/21/2027 12:31 PM"), column("21.01.2027"),
                     column("21 Jan 2027", "2027-01-21")):
            with self.subTest(date=date):
                row = record(requested_by=date, opened_by=column("Jane Doe", "u1"))
                parsed = sync._parse_sn_row(row, ea_lead_field="requested_by")
                self.assertEqual(parsed["requested_by"], "Jane Doe")
                self.assertEqual(parsed["due_date"], date["display_value"])
                self.assertEqual(parsed["sn_ea_lead"], "")

    def test_empty_and_missing(self):
        for row in (record(), record(submitter=column(), opened_by=column("", "a" * 32))):
            self.assertEqual(sync._parse_sn_row(row)["requested_by"], "")
            self.assertEqual(sync._parse_sn_row(row)["due_date"], "")

    def test_invalid_columns_refused_before_get(self):
        with patch.object(sync, "_sn_get_rows") as get:
            for bad in ("u_bad,field", "Name", "a" * 81, "u_bad\n", "a^b"):
                for key, value in (("requested_by_fields", [bad]), ("ea_lead_field", bad)):
                    with self.assertRaisesRegex(ValueError, "demands_sn_" + key):
                        sync.fetch_demands_readonly("https://sn.corp.example.mil", "user", "pw",
                                                    [NUM], **{key: value})
            get.assert_not_called()


class SyncedLead(unittest.TestCase):
    setUp = store_tests.TestDemandsStoreSQLite.setUp
    tearDown = store_tests.TestDemandsStoreSQLite.tearDown

    def refresh(self, rows, **options):
        with closing(sqlite3.connect(self.tmp.name)) as conn, patch.object(sync, "_sn_get_rows", return_value=rows) as get:
            sync.sync_demands(conn, "https://sn.corp.example.mil", "user", "pw", sync_attachments=False, **options)
        params = get.call_args[0][4]
        self.assertEqual(params["sysparm_display_value"], "all")
        return params["sysparm_fields"].split(",")

    def test_custom_columns_import_and_refresh(self):
        row = record(submitter=column("Other", "u1"), u_sponsor=column("Jane Doe", "u2"),
                     requested_by=column("2027-01-21"))
        for opts in (dict(import_query="active=true"), {}):
            fields = self.refresh([row], requested_by_fields=["u_missing", "u_sponsor"],
                                  ea_lead_field="u_sponsor", **opts)
            self.assertEqual(fields.count("u_sponsor"), 1)
            self.assertIn("u_missing", fields)
            self.assertIn("requested_by", fields)
            d = self.store.get_demand(NUM)["demand"]
            self.assertEqual((d["requested_by"], d["ea_lead"], d["due_date"]), ("Jane Doe", "Jane Doe", "2027-01-21"))
            self.assertEqual(self.store.list_demands(user_cn=ME, mine=True)["demands"][0]["mine_reasons"],
                             ["ea_lead", "requested_by"])

    def test_default_off_then_filter_sort_mine_then_off(self):
        rows = [record(assigned_to=column("S. Ellis", "u1")), record(OTHER, assigned_to=column("Jane DOE", "u2"))]
        fields = self.refresh(rows, import_query="active=true")
        self.assertTrue({"submitter", "requested_by", "opened_by"}.issubset(fields))
        self.assertNotIn("assigned_to", fields)
        self.assertEqual(self.store.get_demand(NUM)["demand"]["ea_lead"], "")
        self.refresh(rows, ea_lead_field="assigned_to")
        result = self.store.list_demands(user_cn=ME, sort="ea_lead", limit=1)
        self.assertEqual(result["demands"][0]["number"], OTHER)
        self.assertTrue(result["demands"][0]["ea_lead_from_sn"])
        self.assertEqual(result["quick_counts"]["mine"], 1)
        self.assertEqual(self.store.list_demands(sort="ea_lead", after=result["next_after"])["demands"][0]["number"], NUM)
        self.assertEqual(self.store.list_demands(ea_lead="S. Ellis")["matched"], 1)
        self.assertEqual(self.store.list_demands(ea_lead="__none__")["matched"], 0)
        self.assertEqual(self.store.list_demands(user_cn=ME, mine=True)["demands"][0]["mine_reasons"], ["ea_lead"])
        self.refresh(rows, ea_lead_field="")
        self.assertEqual(self.store.list_demands(ea_lead="__none__")["matched"], 2)
        self.assertEqual(self.store.list_demands(user_cn=ME, mine=True)["matched"], 0)
        self.assertFalse(self.store.get_demand(OTHER)["demand"]["ea_lead_from_sn"])

    def test_portal_override_survives_sync(self):
        row = record(demand_manager=column("S. Ellis", "u1"))
        self.refresh([row], import_query="active=true", ea_lead_field="demand_manager")
        self.assertEqual(self.store.update_demand(NUM, {"ea_lead": "J. Chen"}, "Writer")[0], 200)
        row["demand_manager"] = column("Jane Doe", "u2")
        self.refresh([row], ea_lead_field="demand_manager")
        doc = self.store.get_demand(NUM)
        self.assertEqual(doc["demand"]["ea_lead"], "J. Chen")
        self.assertFalse(doc["demand"]["ea_lead_from_sn"])
        self.assertEqual(doc["sn_snapshot"]["extra_fields"],
                         [dict(field="demand_manager", label="Demand manager", value="Jane Doe")])
        self.assertEqual(self.store.list_demands(user_cn=ME, mine=True)["matched"], 0)
        self.assertEqual(self.store.list_demands(ea_lead="J. Chen")["matched"], 1)
        self.store.update_demand(NUM, {"ea_lead": ""}, "Writer")
        self.assertEqual(self.store.get_demand(NUM)["demand"]["ea_lead"], "Jane Doe")
        del row["demand_manager"]
        self.refresh([row], ea_lead_field="demand_manager")
        self.assertEqual(self.store.get_demand(NUM)["demand"]["ea_lead"], "")

    def test_portal_snapshot_writer_keeps_metadata_out_of_extra_fields(self):
        self.store.create_demand(dict(number=NUM, title="SITEA"), "Writer")
        row = record(assigned_to=column("Jane Doe", "u1"))
        self.store.apply_sn_snapshots([sync._parse_sn_row(row, ea_lead_field="assigned_to")])
        self.assertEqual(self.store.get_demand(NUM)["demand"]["ea_lead"], "Writer")
        self.store.update_demand(NUM, {"ea_lead": ""}, "Writer")
        doc = self.store.get_demand(NUM)
        self.assertEqual(doc["demand"]["ea_lead"], "Jane Doe")
        self.assertEqual(doc["sn_snapshot"]["extra_fields"], [])
        self.assertEqual(self.store.act_input(NUM)["extra"], [])

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_register_board_sheet_and_edit(self):
        self.refresh([record(submitter=column("Jane Doe", "u1"))], import_query="active=true", ea_lead_field="submitter")
        data = [self.store.list_demands(act_enabled=False), self.store.list_demands(board=True, act_enabled=False),
                self.store.get_demand(NUM, can_write=True, act_enabled=False)]
        script = Path(store_tests.FILES) / "static" / "demands.js"
        # Run the real client against store responses with a minimal offline DOM.
        probe = r"""
const assert = require("assert"), fs = require("fs"), vm = require("vm");
const docs = JSON.parse(fs.readFileSync(0, "utf8")), js = fs.readFileSync(process.argv[1], "utf8");
for (const [i, search] of ["", "?view=board", "?id=" + docs[2].demand.number].entries()) {
    const app = {getAttribute() {}, querySelector() {}, addEventListener(k, fn) { this[k] = fn; }};
    const dialog = {classList: {add() {}}, addEventListener() {}, querySelector() { return {}; }, showModal() {}};
    const document = {activeElement: {dataset: {}}, addEventListener() {}, querySelector() {},
        getElementById(id) { return {"demands-app": app, "dm-dialog": dialog}[id]; }};
    vm.runInNewContext(js, {document, location: {search}, history: {replaceState() {}},
        window: {addEventListener() {}, matchMedia() { return {}; }}, URLSearchParams, clearTimeout, clearInterval,
        fetch: async () => ({ok: true, json: async () => docs[i]})});
    setImmediate(() => {
        assert.match(app.innerHTML, /Jane Doe[^]*?<small class="dm-dim">from ServiceNow<\/small>/);
        if (i === 2) {
            app.click({preventDefault() {}, target: {closest(s) {
                if (s === "[data-act]") return {getAttribute: () => "edit"};
            }}});
            assert.match(dialog.innerHTML, /name="ea_lead" value="" placeholder="Jane Doe /);
        }
    });
}
"""
        subprocess.run(["node", "-e", probe, str(script)], input=json.dumps(data), text=True, check=True)


if __name__ == "__main__":
    unittest.main()
