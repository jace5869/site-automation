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

Portal administrators (`portal_admins` / `portal_admin_groups`) always have access. By default, the read and write groups above grant View and Edit respectively. Prepare additional grants for groups and card names on [Admin > Page access](SITE_PORTAL.md#page-access). To apply them, set `portal_page_access_enforce: true` and run **Site portal - deploy**. The configured groups keep their access for portal viewers. Edit includes View. View allows people to update their own read marker (`POST /api/demands/<number>/read`). All other writes require Edit and are audited in `demand_activity` and the portal log.

## Search and filters

Press **/** in the register or board to search every demand you can view. Search ignores case and looks for all the words across the number, title, portfolio and ServiceNow **Requested by** name. Try `342` for a partial number or `1342` for **Open DMNDN0001342**. The direct link appears even when filters hide the exact match.

Choose any combination of **Portfolio**, **Stage** (ServiceNow state), **Requested by** and **EA lead**. A demand must match one selected value in each field you use. Each menu counts matches with the other filters applied. Use **Only** to replace a selection, **×** to remove a chip or **Clear all** to start over. Completed and Canceled are hidden by default. Choose **Show** on a folded board lane or turn off **Hide completed/canceled** to include them.

The quick views show how many results each would give with your current search and field selections.

- **All** includes every match.
- **Mine** includes demands where your card CN is the EA lead, you posted a message or uploaded an attachment, or the ServiceNow requester matches your display name (First Last, ignoring case). People with the same name can both match. This does not grant access. The importer alone does not count.
- **Needs first look** uses your configured EA states (normally Screening and Qualified) with no EA step or First look. The ServiceNow-only view uses the first configured active state. The combined view uses Intake and First look.
- **Stale over 14 days** means at least 15 full days since the last update.

The Register shows 25 demands per page by default. Choose **25**, **50** or **100** under the table. Your browser remembers the choice when storage is available. Use **Prev**, a page number or **Next** to move through the matches. Changing the search, filters, quick view, sort or page size returns to page 1. Select a column heading to sort.

Each Board lane shows its first 25 cards in the current sort order. Select **+ N more** to open the Register filtered to that stage. Counts cover all matches.

**Copy link** keeps the search, filters, quick view, sort, view, page and page size. The link’s `page` and `size` take precedence over browser defaults. Returning from a demand restores them. Recipients need their own Demands access and **Mine** uses their identity.

## Report database grants

When `portal_demands: true`, the portal creates and maintains its tables idempotently at startup (`CREATE TABLE IF NOT EXISTS`):

- `site_reports.demands`, `demand_tap_revisions`, `demand_messages`, `demand_attachments`, `demand_decisions`, `demand_sn_snapshots`, `demand_user_reads`, `demand_sync_meta`: `SELECT, INSERT, UPDATE, CREATE, ALTER` (`ALTER` on `site_reports.demands` and every `demand_*` table allows schema upgrades to add columns)
- `demand_publish` needs SELECT, INSERT, UPDATE and CREATE for the portal and the publish job. See [Publish to ServiceNow](#publish-to-servicenow).
- `demand_act_reviews` needs SELECT, CREATE, INSERT, UPDATE and DELETE. `demand_act_decisions` needs SELECT, CREATE, INSERT and DELETE.
- For [Ask ACT](PORTAL_ASK_ACT.md), grant SELECT, CREATE and INSERT on `ask_act_log` and SELECT, CREATE, INSERT and UPDATE on `ask_act_history` to the portal database login.
- `demand_activity` (immutable audit log): `SELECT, INSERT, CREATE, ALTER` only (never updated or deleted)

## Attachment text for Ask ACT

On MySQL 8.4 grant SELECT, INSERT, UPDATE, CREATE and DELETE on `site_reports.demand_attachment_text` to the demand sync/review job login. Grant only SELECT on this table to the portal login. The job creates the table if missing, including on SQLite where access follows database file permissions. Protect the cache and backups like the original files. The cache holds extracted text before Ask ACT scrubs it.

Run **Site portal - deploy**. Text starts appearing after the next **ServiceNow - demand sync**. Each scheduled sync reads up to `demands_text_per_run` new or changed files (default 50), including portal uploads, even with `demands_act_review: false`. Extraction needs no model call. Scheduled reviews wait for outstanding files. A manually requested review fills any gaps for that demand. The job reuses cached results by attachment ID and content hash and retries missing PDF support once `pdftotext` is available. The existing upload and archive limits apply. Expanded text must also fit MySQL MEDIUMTEXT (less than 16 MiB in UTF-8).

See [Ask ACT](PORTAL_ASK_ACT.md#demand-evidence) for the evidence order, per-file status and citations.

## TAP `.docx` uploads

Drag and drop a `.docx` onto the Register or Board, or click **Upload TAP** / **Upload new revision**. The demand number is parsed from the start of the filename (`DMNDN0001234_...docx`, case-insensitive); if absent, the modal asks for the number.

- Unknown demand numbers create a new demand in stage **Intake**; known numbers add the next revision (`v2`, `v3`, ...).
- The portal extracts headings, paragraphs, and simple tables using Python's standard library (`zipfile` + `xml.etree.ElementTree`) with size (20 MB), zip-bomb, and XML entity guards. Raw HTML from `.docx` files is never rendered.
- Original `.docx` files and discussion/artifact attachments are stored in the report database and downloadable with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`.

## Artifact labels

Keep **Auto (from the rules)** when attaching a file in Discussion or uploading it in **Artifacts**. The preview shows the predicted label. ServiceNow sync uses the same rules in order, ignoring case. Underscores, spaces and punctuation separate words.

| Label | First matching rule |
| --- | --- |
| TAP · violet | The name contains the word `TAP`, with any extension. |
| Quote · teal | A whole word matches `quote`, `quotation`, `pricing`, `price`, `estimate`, `bom` or `rom`. |
| Diagram · blue | The extension is `.vsd`, `.vsdx` or `.drawio`, or a PNG, JPG, JPEG, SVG or PDF has the word `diagram`, `topology`, `architecture` or `flow` in its name. |
| Email · orange | The extension is `.msg` or `.eml`. |
| Other · grey | No rule matched. |

Hover over an **auto** chip to see the rule. Select a label above the list to filter by it. Counts cover all artifacts. Writers can change a file’s label to remove the auto marker and keep that choice on later syncs. Existing labels are preserved during upgrade.

## Formalize with ACT

In **Discussion**, write a draft and choose **Formal**, **Concise** or **Executive summary**. Click **Formalize with ACT** or press **Alt+F** in the composer. This feature is available to Demands writers when ACT is enabled.

The portal scrubs and masks the draft before sending it to ACT. It leaves out attachments and the rest of the discussion. Open **What was sent (scrubbed, names masked)** to inspect the text. The request shares [Ask ACT](PORTAL_ASK_ACT.md) limits and records the masked draft in `ask_act_log` under `formalize`.

Review the changes inline or side by side. Removed words appear struck through and additions are highlighted. Check names, numbers and facts before accepting. **Discard** keeps your wording. **Accept** replaces the draft with editable plain text. Only **Post message** sends it to the discussion.

## ACT review

**ACT writes a draft for the EA team. Accepting a suggestion changes only the portal.** In the register, **Ready** means a draft is available. **Outdated** means that the TAP revision or ServiceNow description changed. A dash means there is no ready draft. Open the sheet to see the review first, including its sources, unread material, model and AAP job.

**Requested** shows who asked for the review while AAP queues the job. **Running** means ACT is reading. Open the ACT review tab for elapsed time and the job link.
Everyone sees the same status. A second request is blocked until the review finishes, the job ends or the request expires. If the job ends before ACT starts, you can run it again.
When your draft is ready, a notice appears even if you are viewing another demand or the register.

Check each quote against the source before accepting a suggestion. **Accept** and **Accept selected** copy the suggested values into the portal field block with your name and the date. **Dismiss** leaves the current value alone. **Ask in Discussion** inserts a quote and places the cursor on the next line. Edit the message and post it when ready. Readers can inspect and copy the summary. Only Demands writers can run a review, decide fields or post a question.

### Set up

1. Grant the report DB accounts the table privileges above. Run **Site portal - deploy** to create the tables and add `demands.ea_fields_json`. SA-DEM-01 identifies a missing ALTER grant. SA-DEM-02 lists missing review table grants. Only the two review tables need DELETE for retention.
2. Run **AAP - set up job templates** with `aap_templates_credentials.act_model_key` set to the **ACT model key** credential name. For an existing template, match credentials and prompts or update it in AAP. Check **ServiceNow - demand sync** has **ServiceNow API**, **Report database** and **ACT model key**, Prompt on launch for Variables **off**, Concurrent jobs off, and Execute for the portal account. Enable a survey with exactly one optional Text question named `demands_act_only` (minimum 0, maximum 12 characters, blank default). Remove any other survey questions from an existing template. The setup job prefers the template organization, then a single matching organization where it has Use.
3. Use the all-in-one EE with `poppler-utils` for PDF text. The site's ACT provider must be approved for whole documents. Reviews use shared ACT evidence mode, including the site's pseudonymization and name settings. `site_act_enabled: false` stops model calls.
4. To review changed demands after each scheduled sync, enable `demands_act_review` on the sync template. The defaults are shown below. Put shared field names in `group_vars/all.yml` to use them on both the deploy and sync jobs. A list, JSON list string or comma-separated text works.

```yaml
demands_text_per_run: 50
demands_act_review: false
demands_act_per_run: 5
demands_act_max_chars: 600000
demands_act_model_timeout: 180
demands_act_fields: [Business need, Scope, In scope sites, Out of scope, Dependencies, Target date, Security impact, Stakeholders]
```

ACT reads the latest TAP including tables, the ServiceNow description and synced extra fields, attachments, then Discussion. DOCX, XLSX, PPTX, plain TXT, CSV, EML and Markdown are read in the EE. PDF needs a text layer and `pdftotext`. Check the unread list for pictures, unavailable files, unsupported formats, failed parts or missing PDF support. Long inputs go to ACT in parts for facts and references, followed by one combined review.

The job compares input hashes, ignores unchanged reads and processes the oldest changes first. Remaining demands wait for the next run. **Run ACT review** or **Run ACT review again** launches the same template with only the selected number in `demands_act_only` (for example `DMNDN0000001`). This skips the ServiceNow import and bypasses the hash check, even when automatic review is off. Leave this variable blank or unset on schedules. If ACT returns unreadable JSON twice, the tab shows the failure. Use the button to retry unchanged material.

The report DB keeps the last five reviews per demand and their decisions. Accepted portal fields survive rotation. The activity log records launches, review status and decisions. The portal also copies AAP status events from the report DB into its journal.

## ServiceNow sync

The AAP job template **ServiceNow - demand sync** (`playbooks/servicenow_demand_sync.yml`, created by **AAP - set up job templates**) runs on a 15-minute schedule with **Concurrent jobs** off and uses the **ServiceNow API**, **Report database** and **ACT model key** credentials.

- **Strictly read-only against ServiceNow:** issues HTTP `GET` requests only against `/api/now/table/dmn_demand` (for tracked demand numbers and optional import filters) and `/api/now/attachment` (when `demands_sn_attachments: true`). The sync job never writes to ServiceNow.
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
- On the detail sheet **Artifacts** tab, synced files carry a **From ServiceNow** tag with name, size, author, timestamp, [artifact label](#artifact-labels), and **Download**. Any downloaded `.docx` from ServiceNow also offers **Use as TAP** (write group only), which runs it through the normal TAP upload path as a new revision (authored by the clicking user, note `from ServiceNow attachment <name>`).

### Stage display (`demands_stage_view` and `demands_sn_states`)

`demands_stage_colors: portal` gives each stage its own colour. Use `servicenow` for a blue current stage, green completed stages and grey future stages.

ServiceNow's synced `state` display value is shown directly (sync never alters portal stages or EA sub-steps). Control how stages appear on `/portal/demands` with one setting, `demands_stage_view`:

- `servicenow_with_ea_steps` (default): main chevron bar shows the 6 ServiceNow states (`Draft`, `Submitted`, `Screening`, `Qualified`, `Approved`, `Completed`, configurable via `demands_sn_states`) read-only with `From ServiceNow, read HH:MM`; any other state (such as `Cancelled` or `On hold`) renders as a red chip. Under **Screening** and **Qualified**, write-group members move the 4 EA sub-steps (`First look`, `TAP drafting`, `TAP review`, `Presented`) via **Move to \<next\>** or by dragging/choosing within the same ServiceNow board column.
- `servicenow_only`: ServiceNow chevrons and board columns only, read-only (no EA sub-steps, move buttons, or board drag).
- `both`: ServiceNow chevrons read-only above the 7-stage portal routing track.

Pre-existing rows with legacy 7-stage values are migrated automatically on schema check (`Intake` -> none, `First look`/`TAP drafting`/`TAP review`/`Presented` kept, `Funded`/`Closed` -> `Presented` done). If ServiceNow returns an empty `description`, the **ServiceNow** tab shows `Description: not returned by ServiceNow (field access?)`.

## Publish to ServiceNow

Publishing is off by default. When enabled, a Demands writer can open **Publish to ServiceNow** on a demand, review exactly what will go and choose **Publish** or **Cancel**. The scheduled sync remains GET-only.

Sync the demand first. The portal needs the snapshot’s ServiceNow `sys_id`. If the record ID changes after preview, reopen Publish. The job looks up the number and sends nothing if the ID differs. Only one publish can be queued or running per demand. If another writer already started one, follow the job link when available.

1. **Work note** starts with accepted suggestions from the current ACT review and a discussion summary. Change the **Built from** selections or edit the text directly. Once edited, the text stays yours until you choose **Rebuild from the ticks**. Only the final text goes into `work_notes` (maximum 4,000 characters). Clear it to omit the note. If the same text appears in a successful or partial publish for this demand, tick **Send again** to repeat it.
2. **State** shows the mapped value and the last synced state. Clear the checkbox to omit the change. The portal skips an unmapped stage, an unchanged state or a move backwards when both values appear in the ordered `demands_sn_states` list. If the live state differs from the state you reviewed, the job records a state error and continues with the selected note and files.
3. **Attachments** shows portal files to add and same-name replacements to opt into. Files from ServiceNow stay there. Replacement requires one matching file on the same demand. The portal checks the file ID you reviewed against the latest snapshot. If it changed, reopen Publish. The job checks the same ID in ServiceNow, uploads the new file and only then deletes the old one.

Follow the AAP job in the dialog or open **ServiceNow → Publish history** for the last 100 requests, who sent them, when, the note, state, files, results and job links. A partial result means some changes went through. Check the record before sending only the missing items. The portal never retries automatically. Sync refreshes the snapshot on its next run.

If a request stays queued without a job ID for more than ten minutes, opening Publish history marks it failed. Check Jobs and ServiceNow before publishing again.

**Known limit** — Another writer can change the state between the job’s GET and PATCH. The Table API has no conditional PATCH, so the job can overwrite that change.

### Set up publishing

1. Grant the portal and job database logins `SELECT, INSERT, UPDATE, CREATE` on `site_reports.demand_publish`. The portal creates the table at startup. The job also needs `SELECT` on `site_reports.demand_attachments`. Both must use the same report database.
2. In **AAP - set up job templates**, map `aap_templates_credentials.report_db` and `aap_templates_credentials.servicenow_api_writer`. The latter may name the sync's ServiceNow API credential if its account can read demands, write work notes and manage attachments on `dmn_demand`. Otherwise use a second ServiceNow API credential on the same instance. Allow state updates if mapped and attachment deletion for replacements. Keep the sync's `servicenow` mapping unchanged.
3. Run setup and grant the portal account Execute on **ServiceNow - demand publish** (`playbooks/servicenow_demand_publish.yml`). Use Job type **Run**, Variables **Prompt on launch off**, Concurrent jobs **on**, and exactly one optional Text survey question `demands_publish_id` (blank default, minimum 0, maximum 19). Leave this ID unset in inventory. Never schedule this template. The portal passes only the queued ID. Check mode describes the plan and refuses to claim or send it.
4. Set the following on **Site portal - deploy** and redeploy. Replace the example state values with values accepted by your instance. A `stage/EA step` entry takes precedence over the stage alone. The default map is `{}`, which leaves state out of every publish.

```yaml
demands_sn_publish: true
demands_sn_publish_state_map:
  "TAP review": "Screening"
  "Intake/TAP review": "Screening"
  "Presented": "Qualified"
```

### Troubleshooting

| Code | What to check |
| --- | --- |
| SA-SNPUB-01 | Verify the publish playbook, Run mode, survey, Variables prompt and portal Execute grant. |
| SA-SNPUB-02 | Use a queued request from Demands. A claimed ID cannot run again. |
| SA-SNPUB-03 | Check database credentials and grants. For an interrupted job inspect ServiceNow before submitting anything else. |
| SA-SNPUB-04 | Check SN_HOST, writer credentials, CA trust and read access to that demand number. Verify the synced `sys_id` and refresh the snapshot. |
| SA-SNPUB-05 | If Publish is disabled, grant `SELECT, INSERT, UPDATE, CREATE` on `site_reports.demand_publish` and restart the portal. Other Demands features remain available. For a failed ServiceNow update, verify work note permissions and the mapped state value. |
| SA-SNPUB-06 | Refresh sync and check file names, original IDs and attachment read/upload access. |
| SA-SNPUB-07 | The upload succeeded. Verify both files and remove the old one manually if needed. |
