# Demands (`/portal/demands`)

Enterprise architecture and engineering triage for ServiceNow demands (`DMNDN\d{7}`) up to the Technical Assessment Package (TAP), replacing ad-hoc Teams chats.

The tab is **off by default** (`portal_demands: false`).

## Enable the tab

In the Variables of **Site portal - deploy** (or `group_vars/all.yml`):

```yaml
portal_demands: true
portal_demands_title: "Demands"                      # optional one-line rename (nav tab, page headings, Share to Teams)
```

To rename the page later (for example to *Intake* or *Review Queue*), change `portal_demands_title` in one line and redeploy. Card CNs such as `LAST.FIRST.MI.1234567890` display as `First Last` across messages, decisions, activity, EA lead, and uploads while keeping the full CN for identity and permission checks (`@First Last` mentions map back to the full CN).

Open [Admin > Page access](SITE_PORTAL.md#page-access), choose **Demands**, add a group or card name under **View** or **Edit**, and save. Access applies immediately. Portal admins always have access. Existing `portal_demands_read_groups` and `portal_demands_write_groups` seed View and Edit for portal viewers. Without grants or seeds, only admins can open Demands. Edit includes View. View allows people to update their own read marker (`POST /api/demands/<number>/read`). All other writes require Edit and are audited in `demand_activity` and the portal log.

## Search and filters

Press **/** in the register or board to search every demand you can view. Search ignores case and looks for all the words across the number, title, portfolio and ServiceNow **Requested by** name. Try `342` for a partial number or `1342` for **Open DMNDN0001342**. The direct link appears even when filters hide the exact match.

Choose any combination of **Portfolio**, **Stage** (ServiceNow state), **Requested by** and **EA lead**. A demand must match one selected value in each field you use. Each menu counts matches with the other filters applied. Use **Only** to replace a selection, **×** to remove a chip or **Clear all** to start over. Completed, Canceled and Rejected are hidden by default. Choose **Show** on a folded board lane or turn off **Hide completed/canceled/rejected** to include them.

The quick views show how many results each would give with your current search and field selections.

- **All** includes every match.
- **Mine** includes demands where your card CN is the portal EA lead, you posted a message or uploaded an attachment, or the ServiceNow requester or displayed ServiceNow EA lead matches your display name (First Last, ignoring case). If two users share a name, both match. This does not grant access. The importer alone does not count.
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

## Attachment text for ACT review

On MySQL 8.4 grant SELECT, INSERT, UPDATE, CREATE and DELETE on `site_reports.demand_attachment_text` to the demand sync job login. Grant only SELECT on this table to the portal login. The job creates the table if missing, including on SQLite where access follows database file permissions. Protect the cache and backups like the original files. The job scrubs text before caching it. The portal scrubs it again before use.

Run **Site portal - deploy**. Text starts appearing after the next **ServiceNow - demand sync**. Each scheduled sync reads up to `demands_text_per_run` new or changed files (default 50), including portal uploads, even with `demands_act_review: false`. Extraction needs no model call. Scheduled reviews wait for outstanding files. A manual review lists pending files as **Not read yet**. Run it again after sync to include them. The job reuses cached results by attachment ID and content hash and retries missing PDF support once `pdftotext` is available. The existing upload and archive limits apply. Expanded text must also fit MySQL MEDIUMTEXT (less than 16 MiB in UTF-8).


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
| Business case · pink | A whole word matches `bca`, `cba`, `justification` or `businesscase`, or the name has `business` followed by `case`. Checked before Quote, so `BCA_ROM_estimate.xlsx` is a Business case. |
| Quote · teal | A whole word matches `quote`, `quotation`, `pricing`, `price`, `estimate`, `bom` or `rom`. |
| Diagram · blue | The extension is `.vsd`, `.vsdx` or `.drawio`, or a PNG, JPG, JPEG, SVG or PDF has the word `diagram`, `topology`, `architecture` or `flow` in its name. |
| Other · grey | No rule matched. |

Hover over an **auto** chip to see the rule. Select a label above the list to filter by it. Counts cover all artifacts. Writers can change a file’s label to remove the auto marker and keep that choice on later syncs. Existing labels are preserved during upgrade. 1.179.0 retired the Email label: files labelled Email became Other (change them by hand if needed).

Discussion offers @mention buttons for this demand’s EA lead, message authors and TAP or attachment uploaders, excluding you. Type `@` and a name to search everyone seen on the site.

## Formalize with ACT

In **Discussion**, write a draft and choose **Formal**, **Concise** or **Executive summary**. Click **Formalize with ACT** or press **Alt+F** in the composer. This feature is available to Demands writers when ACT is enabled.

The portal scrubs and masks the draft before sending it to ACT. It leaves out attachments and the rest of the discussion. Open **What was sent (scrubbed, names masked)** to inspect the text. The request shares [Ask ACT](PORTAL_ASK_ACT.md) limits and records the masked draft in `ask_act_log` under `formalize`.

Review the changes inline or side by side. Removed words appear struck through and additions are highlighted. Check names, numbers and facts before accepting. **Discard** keeps your wording. **Accept** replaces the draft with editable plain text. Only **Post message** sends it to the discussion.

## ACT review

Open **ACT review** on a demand and choose **Run ACT review**. The portal streams progress as it checks the latest TAP including tables, cached files, demand fields, all synced ServiceNow fields and Discussion. Open the tab during a run to follow it. A demand can have one running review. Completed, Canceled and Rejected demands show why Run is disabled.

Check **Gaps** and **Risks** against their source quotes. Filter by **All**, **Gaps**, **Risks** or **High** severity. **Ask in Discussion** inserts a draft question with the evidence for you to edit and post. Expand **Suggested fields** to check current values and evidence. **Accept** and **Accept selected** copy suggestions into portal fields only, with your name and date. **Dismiss** leaves values alone. Readers can inspect results and copy the summary. Only Demands writers can start or stop reviews, decide fields and post questions.

The portal leaves out invalid entries and all suggestions for a repeated field name. The source list shows how many entries it left out in each group. The summary stays available even if it leaves out every entry.

**Stop** and failures keep the last finished draft. Choose **Retry** after a failure. The portal asks again once for prose, invalid JSON or a problem with the review structure or summary. A cut answer stops the review immediately. **Outdated** means the reviewed input changed. Run again before accepting further suggestions. Check the source list for withheld tables, unavailable text and files awaiting extraction. The report DB retains five attempts per demand, protecting the last finished draft and its decisions. Accepted portal fields survive rotation. Activity and the portal journal record review events.

### Set up

1. Check the grants above. Run **Site portal - deploy** with the same **ACT model key** used by Ask ACT. The schema upgrade adds `demand_sync_meta.review_limit`. SA-DEM-01 identifies a missing ALTER grant and SA-DEM-02 lists missing review table grants.
2. Keep the **ServiceNow - demand sync** schedule. No new template or survey is needed. The old optional `demands_act_only` survey is harmless and may be removed. The sync only imports and extracts text. It needs no ACT credential. Use the all-in-one EE with `poppler-utils` for PDF text.
3. Approve the ACT provider for whole documents. Reviews share Ask ACT redaction, pseudonymization and concurrency limits. `site_act_enabled: false` disables manual and automatic reviews. Long inputs go to ACT in parts for facts and quotes, then one combined review.
4. To enable automatic reviews, set `demands_act_review: true` on sync. After extraction the portal picks up one batch, compares input hashes and processes the oldest changed demands sequentially, up to `demands_act_per_run`. Remaining work waits for the next sync. Put the following defaults in shared inventory or set them on the indicated templates.

```yaml
# ServiceNow - demand sync
demands_text_per_run: 50
demands_act_review: false
demands_act_per_run: 5

# Site portal - deploy
demands_act_max_chars: 600000
demands_act_max_tokens: 32768
demands_act_model_timeout: 600
demands_act_fields: [Business need, Scope, In scope sites, Out of scope, Dependencies, Target date, Security impact, Stakeholders]
```

Each review request has up to 600 seconds. Set `demands_act_max_tokens` to an integer from 1024 to 1000000 for the output limit, or 0 for ACT's own limit. If ACT reports a model error on the first request with a limit, the portal retries without it and uses ACT's own limit for the rest of that run. Other Ask ACT requests keep their own settings.

### When a review fails

| Code | What it means | What to do |
|---|---|---|
| ACT-R03 | Unexpected failure, or an older review without a specific code | Look up the demand number in the portal journal. Older runs may have no details. |
| ACT-R04 | The answer ended inside the review JSON | Raise `demands_act_max_tokens` within the model's limit and run **Site portal - deploy**. |
| ACT-R05 | After a retry, the answer still had invalid JSON, a bad summary or the wrong review structure | Check the rule shown and run the review again. |
| ACT-R06 | The model replied in prose twice | Run the review again. |
| ACT-R07 | The ACT result file is missing or unreadable | Check portal temporary storage and retry. |
| ACT-R08 | Inputs changed before ACT could read them | Reload the demand and retry. |
| ACT-R09 | The demand state blocks review | Check the state in ServiceNow. |
| ACT-R10 | The portal could not read the evidence | Check the TAP and attachments and retry. |
| ACT-R11 | The portal could not save or reload the review | Check the report database and reopen the demand. A portal admin sees the real database error under the message, until the next review starts or the portal restarts. |
| ACT-R12 | The review worker could not start | Check portal resources and retry. |
| SA-ASK-01 | Missing model key | Attach the ACT model key credential to **Site portal - deploy** and run it. |
| SA-ASK-02 | ACT reported a model error | Check the provider, key and connection. |
| SA-ASK-03 | A model request timed out | Check model speed. If needed, raise `demands_act_model_timeout` and run **Site portal - deploy**. |

## ServiceNow sync

The AAP job template **ServiceNow - demand sync** (`playbooks/servicenow_demand_sync.yml`, created by **AAP - set up job templates**) runs on a 15-minute schedule with **Concurrent jobs** off and uses the **ServiceNow API** and **Report database** credentials.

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

### Requested by, due date and EA lead

Set these on **ServiceNow - demand sync** or in `group_vars/all.yml`. The defaults are

```yaml
demands_sn_requested_by_fields: [submitter, requested_by, opened_by]
demands_sn_ea_lead_field: ""
```

**Requested by** uses the first nonempty display name in the list. Sync skips missing columns, dates and date-times. To try a site column first, use `[u_requester, submitter, requested_by, opened_by]`. A date in `requested_by` fills an empty `due_date` even if you leave that column out of the list. An existing due date takes priority.

**EA lead** stays portal-only by default. To use the submitter as lead, set `demands_sn_ea_lead_field` to `submitter`. Use `assigned_to` or `demand_manager` if that column holds the EA at your site. The same column name rules as for extra fields apply.

The register, board and demand sheet show **from ServiceNow** when the portal lead is empty and the chosen column supplies a name. The EA lead filter and sort use the displayed lead. Any portal lead, including one set at creation, takes priority and survives sync. Clear it in **Edit** to use the synced lead. Set the option back to `""` and run sync to turn this off for refreshed demands.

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
| SA-DEM-03 | The report database did not answer in time.<br>**ServiceNow - demand sync** can lock demand and attachment rows while saving. The portal waits about 25 seconds for a row lock.<br>Wait for the sync job to finish, then reload Demands. Run **Site portal - deploy** when no demand sync is running. |
| SA-DEM-04 | The Demands database refused or failed the request (MySQL error `<N>` when the driver supplied one).<br>Common numbers: login refused (`1045`), right missing (`1142`/`1044`), server not reachable (`2003`), or another MySQL error number.<br>The full database error text is written only to the portal container log (never shown in the browser or audit line). |
| SA-SNPUB-01 | Verify the publish playbook, Run mode, survey, Variables prompt and portal Execute grant. |
| SA-SNPUB-02 | Use a queued request from Demands. A claimed ID cannot run again. |
| SA-SNPUB-03 | Check database credentials and grants. For an interrupted job inspect ServiceNow before submitting anything else. |
| SA-SNPUB-04 | Check SN_HOST, writer credentials, CA trust and read access to that demand number. Verify the synced `sys_id` and refresh the snapshot. |
| SA-SNPUB-05 | If Publish is disabled, grant `SELECT, INSERT, UPDATE, CREATE` on `site_reports.demand_publish` and restart the portal. Other Demands features remain available. For a failed ServiceNow update, verify work note permissions and the mapped state value. |
| SA-SNPUB-06 | Refresh sync and check file names, original IDs and attachment read/upload access. |
| SA-SNPUB-07 | The upload succeeded. Verify both files and remove the old one manually if needed. |
