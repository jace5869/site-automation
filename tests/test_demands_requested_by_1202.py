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
            for bad in ("u_bad,field", "Name", "a" * 81, "u_\nbad", "a^b"):
                for key, value in (("requested_by_fields", [bad]), ("ea_lead_field", bad)):
                    with self.assertRaisesRegex(ValueError, "demands_sn_" + key):
                        sync.fetch_demands_readonly("https://sn.corp.example.mil", "user", "pw",
                                                    [NUM], **{key: value})
            get.assert_not_called()

    def test_survey_columns(self):
        row = record(submitter="Jane Doe", requested_by="J. Chen")
        for fields in ("", [""], [], " submitter , requested_by ", ["submitter", " requested_by"],
                       (" submitter ", "", "requested_by", "submitter")):
            with self.subTest(fields=fields):
                columns = sync.build_sysparm_fields(requested_by_fields=fields).split(",")
                self.assertEqual(columns.count("submitter"), 1)
                self.assertEqual(columns.count("requested_by"), 1)
                if fields in ("", [""], []):
                    self.assertIn("opened_by", columns)
                with patch.object(sync, "_sn_get_rows", return_value=[row]):
                    parsed, = sync.fetch_demands_readonly("https://sn.corp.example.mil", "user", "pw", [NUM],
                                                           requested_by_fields=fields, ea_lead_field=" requested_by ")
                self.assertEqual((parsed["requested_by"], parsed["sn_ea_lead"]), ("Jane Doe", "J. Chen"))
        with patch.object(sync, "_sn_get_rows", return_value=[row]):
            rows, _ = sync.fetch_demands_by_query("https://sn.corp.example.mil", "user", "pw", "active=true",
                                                   requested_by_fields=" requested_by,submitter,requested_by ",
                                                   ea_lead_field="  ")
        self.assertEqual((rows[0]["requested_by"], rows[0]["sn_ea_lead"]), ("J. Chen", ""))
        with self.assertRaisesRegex(ValueError, "demands_sn_requested_by_fields"):
            sync.build_sysparm_fields(requested_by_fields=" Submitter ")

    def test_null_column_options(self):
        with patch.object(sync, "AnsibleModule", side_effect=StopIteration) as module:
            with self.assertRaises(StopIteration):
                sync.main()
        spec = module.call_args.kwargs["argument_spec"]
        for key in ("requested_by_fields", "ea_lead_field"):
            self.assertIsNone(spec[key]["default"])
        self.assertEqual(sync.build_sysparm_fields((), None, None), ",".join(sync.SN_FIELDS))
        with patch.object(sync, "_sn_get_rows", return_value=[record(opened_by="Jane Doe")]):
            parsed, = sync.fetch_demands_readonly("https://sn.corp.example.mil", "user", "pw", [NUM],
                                                   requested_by_fields=None, ea_lead_field=None)
        self.assertEqual((parsed["requested_by"], parsed["sn_ea_lead"]), ("Jane Doe", ""))

    def test_raw_name_fallback_and_reference_ids(self):
        sid = "aB12" * 8
        for value, expected in ((sid, ""), ({"value": sid}, ""), (column("", sid), ""),
                                (column("", "Jane Doe"), "Jane Doe"), ({"value": "Jane Doe"}, "Jane Doe")):
            with self.subTest(value=value):
                self.assertEqual(sync._person(value), expected)

    def test_display_id_is_not_a_name(self):
        self.assertEqual(sync._person(column("ABCDEF01" * 4, "Jane Doe")), "")

    def test_month_name_dates_and_people(self):
        for date in ("21 Jan 2027", "21-Jan-2027", "Jan 21, 2027", "January 21, 2027"):
            for suffix in ("", " 12:31 PM"):
                with self.subTest(date=date, suffix=suffix):
                    row = record(requested_by=date + suffix, opened_by="Jane Doe")
                    parsed = sync._parse_sn_row(row, ea_lead_field="requested_by")
                    self.assertEqual((parsed["requested_by"], parsed["sn_ea_lead"]), ("Jane Doe", ""))
                    self.assertEqual(parsed["due_date"], date + suffix)
        for name in ("Jan Mayer", "May Lee 3rd", "April O'Neil"):
            self.assertEqual(sync._person(name), name)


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

    def test_mine_matches_card_lead_by_display_name(self):
        self.refresh([record(assigned_to=ME)], import_query="active=true", ea_lead_field="assigned_to")
        result = self.store.list_demands(user_cn="Jane Doe", mine=True)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["demands"][0]["mine_reasons"], ["ea_lead"])

    def mysql_register_lead(self):
        # Exercise the MySQL SELECT locally, including implicit array wrapping and JSON null.
        def extract(raw, path):
            obj = json.loads(raw)
            item = obj[0] if isinstance(obj, list) else obj
            return json.dumps(item["sn_ea_lead"])

        conn = sqlite3.connect(self.tmp.name)
        conn.create_function("JSON_EXTRACT", 2, extract)
        conn.create_function("JSON_UNQUOTE", 1, lambda raw: json.loads(raw) if raw.startswith('"') else raw)
        conn.create_function("JSON_TYPE", 1, lambda raw: {
            list: "ARRAY", dict: "OBJECT", str: "STRING", int: "INTEGER", type(None): "NULL"
        }[type(json.loads(raw))])
        with patch.object(store_tests.ds, "_is_sqlite_conn", return_value=False), \
                patch.object(self.store, "_connect", return_value=conn), \
                patch.object(self.store, "_session_lock_wait"), \
                patch.object(self.store, "_q", side_effect=lambda sql, _: sql.replace("%s", "?")):
            return self.store.list_demands()["demands"][0]["ea_lead"]

    def check_snapshot_lead(self, raw, expected):
        with closing(sqlite3.connect(self.tmp.name)) as conn:
            conn.execute("UPDATE demand_sn_snapshots SET extra_fields_json=? WHERE demand_number=?", (raw, NUM))
            conn.commit()
        with self.subTest(reader="detail", raw=raw):
            self.assertEqual(self.store.get_demand(NUM)["demand"]["ea_lead"], expected)
        with self.subTest(reader="SQLite", raw=raw):
            self.assertEqual(self.store.list_demands(user_cn=ME)["demands"][0]["ea_lead"], expected)
        with self.subTest(reader="MySQL", raw=raw):
            self.assertEqual(self.mysql_register_lead(), expected)

    def test_snapshot_lead_requires_array(self):
        self.refresh([record()], import_query="active=true")
        self.check_snapshot_lead('{"sn_ea_lead":"Jane Doe"}', "")
        self.check_snapshot_lead("invalid JSON", "")
        self.check_snapshot_lead('[{"sn_ea_lead":"Jane Doe"}]', "Jane Doe")

    def test_snapshot_lead_requires_string(self):
        self.refresh([record()], import_query="active=true")
        self.check_snapshot_lead('[{"sn_ea_lead":null}]', "")
        self.check_snapshot_lead('[{"sn_ea_lead":123}]', "")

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
