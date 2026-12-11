# Demands (`/portal/demands`)

Enterprise architecture and engineering triage for ServiceNow demands (`DMNDN\d{7}`) up to the Technical Assessment Package (TAP), replacing ad-hoc Teams chats.

The tab is **off by default** (`portal_demands: false`).

## Enable the tab

In the Variables of **Site portal - deploy** (or `group_vars/all.yml`):

```yaml
portal_demands: true
portal_demands_title: "Demands"                      # optional one-line rename (nav tab, page headings, Share to Teams)
portal_demands_read_groups: ["EA-Demands-Read"]      # [] = portal admins only
portal_demands_write_groups: ["EA-Demands-Write"]    # [] = portal admins only
```

To rename the page later (for example to *Intake* or *Review Queue*), change `portal_demands_title` in one line and redeploy. Card CNs such as `LAST.FIRST.MI.1234567890` display as `First Last` across messages, decisions, activity, EA lead, and uploads while keeping the full CN for identity and permission checks (`@First Last` mentions map back to the full CN).

Access defaults to portal administrators (`portal_admins` / `portal_admin_groups`) when `portal_demands_read_groups` and `portal_demands_write_groups` are empty. Every write is audited in `demand_activity` and the portal log. Read-group members have read-only access with one intentional exception: updating their own unread/read marker (`POST /api/demands/<number>/read`); every other write route requires `portal_demands_write_groups` (or portal admin when empty).

## Report database grants

When `portal_demands: true`, the portal creates and maintains its tables idempotently at startup (`CREATE TABLE IF NOT EXISTS`):

- `site_reports.demands`, `demand_tap_revisions`, `demand_messages`, `demand_attachments`, `demand_decisions`, `demand_sn_snapshots`, `demand_user_reads`, `demand_sync_meta`: `SELECT, INSERT, UPDATE, CREATE, ALTER` (`ALTER` on `site_reports.demands` and every `demand_*` table allows schema upgrades to add columns)
- `demand_activity` (immutable audit log): `SELECT, INSERT, CREATE, ALTER` only (never updated or deleted)

## TAP `.docx` uploads

Drag and drop a `.docx` onto the Register or Board, or click **Upload TAP** / **Upload new revision**. The demand number is parsed from the start of the filename (`DMNDN0001234_...docx`, case-insensitive); if absent, the modal asks for the number.

- Unknown demand numbers create a new demand in stage **Intake**; known numbers add the next revision (`v2`, `v3`, ...).
- The portal extracts headings, paragraphs, and simple tables using Python's standard library (`zipfile` + `xml.etree.ElementTree`) with size (20 MB), zip-bomb, and XML entity guards. Raw HTML from `.docx` files is never rendered.
- Original `.docx` files and discussion/artifact attachments are stored in the report database and downloadable with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`.

## ServiceNow sync

The AAP job template **ServiceNow - demand sync** (`playbooks/servicenow_demand_sync.yml`, created by **AAP - set up job templates**) runs on a 15-minute schedule with **Concurrent jobs** off and uses the existing **ServiceNow API** and **Report database** credentials.

- **Strictly read-only against ServiceNow:** issues HTTP `GET` requests only against `/api/now/table/dmn_demand` (for tracked demand numbers and optional import filters) and `/api/now/attachment` (when `demands_sn_attachments: true`). Nothing is ever written to ServiceNow.
- Writes `demand_sn_snapshots`, field-change diffs to `demand_activity`, and sync timestamps to `demand_sync_meta`.
- The page displays **ServiceNow read at HH:MM, next at HH:MM** (plus **Imported from ServiceNow: `<groups/filter>`** when import is on) and provides **Open in ServiceNow** links (`<servicenow_url>/dmn_demand.do?sys_id=...`).

### Optional import from ServiceNow

By default (`demands_sn_import_groups: []` and `demands_sn_import_query: ""`), sync only refreshes demand numbers the portal already knows. To also import new demands from one or more ServiceNow assignment groups or a pasted ServiceNow list filter, set variables on **ServiceNow - demand sync** (or `group_vars/all.yml`):

```yaml
demands_sn_import_groups: ["Cloud Architecture", "0123456789abcdef0123456789abcdef"]  # group names or 32-hex sys_ids
demands_sn_import_query: ""      # optional ServiceNow encoded query pasted from a dmn_demand list filter
demands_sn_import_states: []     # optional state values (e.g. ["2", "3"]); empty = any state
demands_sn_import_max: 500       # maximum rows paged per sync run (sysparm_limit/sysparm_offset)
```

- When either `demands_sn_import_groups` or `demands_sn_import_query` is set, sync issues strictly `GET` requests against `dmn_demand` with URL-encoded `sysparm_query` (group names via `assignment_group.nameIN`, 32-hex `sys_id`s via `assignment_groupIN`, joined with the encoded query and optional `stateIN` by `^`) and pages with `sysparm_limit` / `sysparm_offset` up to `demands_sn_import_max`.
- Every new `DMNDN\d{7}` number creates a demand in stage **Intake** (`created_by: "ServiceNow sync"`, activity `"imported from ServiceNow"`). Existing demands are updated as before.
- Demands that later leave the import filter are **never deleted or moved**: they remain in their current stage, continue to refresh by number, and log `"no longer in the import filter"` once in `demand_activity`.

### Configurable synced fields (`demands_sn_extra_fields`)

In addition to the core `dmn_demand` columns (`number`, `short_description`, `description`, `state`, `requested_by`, `portfolio`, `business_unit`, `opened_at`, `due_date`, `assignment_group`, `sys_id`, `sys_updated_on`), sync reads the columns listed in `demands_sn_extra_fields` (list of `{field: <sn column>, label: <text>}`). By default it includes 12 standard `dmn_demand` columns: `category`, `type`, `priority`, `approval`, `department`, `demand_manager`, `program`, `investment_class`, `investment_type`, `start_date`, `approved_start_date`, and `approved_end_date`.

- The `description` field is stored as plain text (line breaks preserved, HTML-escaped). The detail sheet shows the first ~400 characters under the title with **Show full description** to expand, and the **ServiceNow** tab shows the full text. Description changes are logged in `demand_activity` (diff clipped like the other fields).

- Column names are validated against `^[a-z][a-z0-9_.]{0,79}$`, requested via `sysparm_fields` with display values, stored in `demand_sn_snapshots.extra_fields_json`, and diffed into `demand_activity` like the core fields. A column ServiceNow does not return is simply absent (no error).
- On the detail sheet, the **ServiceNow** tab lists every synced field with its label, while the title block keeps its fixed fields. The ServiceNow **state** stays shown as ServiceNow names it (for example, `Screening`, `Qualified`) next to the portal stage.
- Any extra field whose label ends in **due** or **due date** (case-insensitive) is also shown under **Next step** in the title block as a dated line, with overdue dates highlighted in red.

#### Finding a column name in ServiceNow

1. Open any Demand record in ServiceNow.
2. Right-click the field's label on the form and choose **Show - `'u_name'`** (the quoted name is the column name), **or** open the form header menu **Configure > Form Layout** and check the field's internal column name.

#### Example: adding custom `u_` due-date columns

```yaml
demands_sn_extra_fields:
  - {field: category, label: "Category"}
  - {field: type, label: "Type"}
  - {field: priority, label: "Priority"}
  - {field: approval, label: "Approval"}
  - {field: department, label: "Department"}
  - {field: demand_manager, label: "Demand manager"}
  - {field: program, label: "Program"}
  - {field: investment_class, label: "Investment class"}
  - {field: investment_type, label: "Investment type"}
  - {field: start_date, label: "Start date"}
  - {field: approved_start_date, label: "Approved start"}
  - {field: approved_end_date, label: "Approved end"}
  - {field: u_arb_due_date, label: "ARB due date"}
  - {field: u_intake_review_due, label: "Intake review due"}
```

### ServiceNow attachments (`demands_sn_attachments`)

By default (`demands_sn_attachments: true`; set `false` to skip), sync lists each synced demand's attachments via `GET /api/now/attachment` and streams `GET /api/now/attachment/<sys_id>/file` only for new or changed attachments (matched by `sys_id` + `hash`/`sys_updated_on`) using the same HTTPS-only, no-redirect rules as the table reads.

- Stored in `demand_attachments` with `source: "servicenow"`, enforcing the same 10 MB per-file / 50 MB per-demand caps and extension allowlist as portal uploads. Files over cap or with a blocked type keep a metadata-only row with a note (no bytes stored).
- Attachments later removed in ServiceNow are marked **removed in ServiceNow** while keeping the row and downloaded bytes.
- If the ServiceNow account receives HTTP `403` on the attachment API, sync logs one clear note per run (`the ServiceNow account cannot read sys_attachment`) and continues syncing demand snapshots.
- On the detail sheet **Artifacts** tab, synced files carry a **From ServiceNow** tag with name, size, author, timestamp, coloured label chip (`TAP`, `Quote`, `Diagram`, `Email`, `Other` — ServiceNow `.docx` files named like a TAP default to `TAP`, else `Other`; write-group members can change labels and filter by label), and **Download**. Any downloaded `.docx` from ServiceNow also offers **Use as TAP** (write group only), which runs it through the normal TAP upload path as a new revision (authored by the clicking user, note `from ServiceNow attachment <name>`).

### Stage display (`demands_stage_view` and `demands_sn_states`)

ServiceNow's synced `state` display value is shown directly (sync never alters portal stages or EA sub-steps). Control how stages appear on `/portal/demands` with one setting, `demands_stage_view`:

- `servicenow_with_ea_steps` (default): main chevron bar shows the 6 ServiceNow states (`Draft`, `Submitted`, `Screening`, `Qualified`, `Approved`, `Completed`, configurable via `demands_sn_states`) read-only with `From ServiceNow, read HH:MM`; any other state (such as `Cancelled` or `On hold`) renders as a red chip. Under **Screening** and **Qualified**, write-group members move the 4 EA sub-steps (`First look`, `TAP drafting`, `TAP review`, `Presented`) via **Move to \<next\>** or by dragging/choosing within the same ServiceNow board column.
- `servicenow_only`: ServiceNow chevrons and board columns only, read-only (no EA sub-steps, move buttons, or board drag).
- `both`: ServiceNow chevrons read-only above the 7-stage portal routing track.

Pre-existing rows with legacy 7-stage values are migrated automatically on schema check (`Intake` -> none, `First look`/`TAP drafting`/`TAP review`/`Presented` kept, `Funded`/`Closed` -> `Presented` done). If ServiceNow returns an empty `description`, the **ServiceNow** tab shows `Description: not returned by ServiceNow (field access?)`.

## Publish to ServiceNow

Publish to ServiceNow comes in a later release. The **Publish to ServiceNow** button in the demand header is permanently disabled with a tooltip noting this, and 1.167.0 never writes to ServiceNow.
