# Ask ACT

Open Containers, Jobs, Actions, Approvals, or a report run and choose **Ask ACT** or press **Alt+A**. Choose a prompt or type a question. Enter sends it and Shift+Enter adds a line. The portal runs ACT directly without launching an AAP job. Stop ends the current request.

From 1.188.0, the **Ask ACT** button (and **Alt+A**) appears in the top bar of every portal page (one button per page). On pages with a row mount point (`data-ask-key="<kind>:<id>"`), clicking Ask ACT on the row opens the same thread inline under the row. A job's banner carries the mount point only when the run is over and went wrong (failed, error, unreachable hosts); a running, waiting or clean run has the bar button only.

From 1.191.1, Ask ACT is **one window over the page** on every width: centred, `min(1240px, 100vw - 64px)` wide and 88 % of the screen high; the whole screen under 951 px. The head holds the title, the **This page / VI & NetApp live** switch, **Start over** (live), history and **Close**; the left rail lists the questions of the conversation (a click scrolls to the answer; hidden under 1100 px); the answer column has the **ACT sees** line with **What is sent**, the thread and the question box. The page under the window is neither moved nor narrowed. **Close**, **Esc** or a click beside the window close it; Tab stays inside while it is open; focus returns to the button. **Show on page** closes the window, then jumps to the rows and marks them. A table wider than the column shows one block per row. There is no docked form and no **Wider** any more (`sa_act_wide_v1` is removed from `localStorage`).

From 1.191.0 (**Ask ACT that helps**):

- **This page contexts**: `job` (only jobs `portal.visible(cn, id)` allows), `actions` (only `template_allowed` cards), and `approval` (only approvals the person may decide or verified self-started runs — `unknown_starter` is never treated as own). Each kind has its own server-side route clause in `/api/ask-act` with default refuse; every refusal stops immediately with one HTTP 403 response and never reads protected data providers. All context text stays scrubbed, masked with the request's `Masker` (including `Requested by` and `Started by`), and capped at `portal_ask_act_max_chars` (120 000 characters) with the **ACT sees the first N** notice.
- **Answers as cards**: `_TASK` asks for one JSON object per line (`summary | item | group | compare | note | done`), with integer row numbers. The server (`ask_act.parse_answer_cards`) validates every block: unknown kinds are ignored, levels are whitelisted, row numbers must match the actual transmitted row IDs, host names must come from trusted structured records (never output text), model-supplied URLs/links/job keys are dropped, sizes are capped, and content is rendered with text nodes only. The browser never parses raw model text into cards: history returns server-revalidated cards (`cards_json`, re-checking current catalogue rights on read), and anything else falls back to clean paragraphs with **Shown as plain text**. Each card shows **Problem**, **Do this**, command boxes with **Copy** and OS chip, and folded **Evidence** with **Show on page** (sticky **Ask ACT marked N rows — Clear** bar).
- **Command safety tag**: every command is displayed as text only (never executed, never linked to a run) and checked server-side by a strict read-only allow-list (`ask_act.command_changes_host`): only a single known read-only command (optionally piped into read-only filters) has no tag; everything else is tagged **changes the host**. Broken ESXi certificate expiry snippets normalize to `Get-VIMachineCertificate -VMHost <host> | Select-Object Subject,NotAfter`.
- **Job buttons (`Open <job>`)**: resolved exclusively from a fixed server-side table (`ask_act.FINDING_JOB_MAP`) using the trusted structured finding kind from the report/job/approval/container record (never from the model's words) against the person's allowed catalogue. Target prefill is included only when it matches a real survey choice of that catalogue card. Buttons open the GET confirm form with one quiet line: **Opens the Run form, never starts the job.** No structured finding kind or missing template renders one grey line: **No job for this yet**.
- **Follow-ups**: the browser sends `previous_id` (an answer ID), never raw previous text. The server loads the stored masked answer only when owner, page kind, page key, current access right, and `read_at` all match; otherwise the question runs without a previous answer and notes it in one line. Inline row cards send that row's own key and keep separate per-row `previous_id` values.
- **Ratings & admin list**: under each answer, **Was this useful? Helpful / Not helpful** records a vote via `/api/ask-act/rate`. Portal admins (`admin_allowed`, never feedback readers) see the **Ask ACT** tab at `/portal/ops/feedback?tab=ask-act` (and JSON at `/api/admin/ask-act-feedback`, CSV at `/portal/ops/feedback.csv?tab=ask-act`) showing masked questions, page kind, rating, status, seconds, and model.

## Live VI & NetApp questions

Live VI & NetApp questions answer strictly from the portal's existing live vCenter, ONTAP, SnapMirror, and snapshot reads (no new vCenter/ONTAP session per question and no writes). The model receives only the scrubbed new question, the previous validated query reading (for follow-ups), and the field schema — never rows, VM names, host names, or IP addresses. Every reply is checked against the whitelist before execution; unknown objects, fields, operators, or sizes are refused.

Objects and per-object page rights:

| Object | Required page right |
| --- | --- |
| `vm`, `host`, `cluster`, `datastore`, `alarm`, `room`, `volume`, `aggregate`, `cause` | `ops` (VI & NetApp) |
| `snapmirror` | `snapmirror` (SnapMirror) |
| `snapshot` (NetApp) | `snapshots` (NetApp snapshots) |

History stores masked table JSON (`columns` + `rows`) and the required live page right (`req_pages`: `ops`, `snapmirror`, or `snapshots`). Reading history or rating a live answer re-checks those rights today; rows without a stored scope are never shown. Unread or incomplete empty SnapMirror reads report **not read** (never "0 broken"), and unknown (`None`) values never match negated or composite filters (three-valued logic). Stale warnings show once in the pinned context bar. Container fleet questions with nothing ticked answer **Tick rows or open a container first.** Input limits match server limits at **4096** characters.

- Ask about another asset or topic without **Start over**. Earlier answers stay visible and the follow-up bar shows which filters apply.
- **Ask ACT about this** on a problem shows its impact and next step without a model key. Typing “What should I check first for …?” searches Object and Problem.
- **Stored suggestions** run saved queries with no API key and no model call.
- **How I read it** chips show active filters; **×** removes a filter and re-runs without calling the model.
- **Tables** support sorting, **Show more**, percentage bars with labeled limits, and **Download CSV** of all matching rows (spreadsheet formula values starting with `=`, `+`, `-`, `@`, tab, or CR are prefixed with `'`). Read times use `report_time_zone` (e.g. `Europe/Berlin`).
- **Has room (N-1)** checks whether adding the requested VMs still fits with one active host down (maintenance excluded) within `portal_ask_act_room_mem_pct` (90 %) memory and `portal_ask_act_room_cpu_pct` (85 %) CPU. When a host lacks required figures, the cluster is shown as **Missing figures** instead of guessing.
- **Show these on VI & NetApp** closes the fly-out, marks matching rows on the VI & NetApp page, and shows a **N rows marked — Clear** bar.
- **Job cards** match templates from `aap/job_templates.yml`, show **Last report** when allowed, and open the Run form prefilled (ACT never launches jobs). Snapshot cleanup always opens the approval workflow **VM snapshot cleanup (with approval)**, never the bare **VM - snapshot cleanup** template. Questions asking to change vCenter are refused with the matching job named.
- **Access checks**: VMware rows, CSV exports, and row marking require access to the **VI & NetApp** page (enforced on the server per request). Job cards show only templates the person may view, and Run only when they may run them.

## Ask for access

When a person lacks access to VI & NetApp or a recommended template, Ask ACT shows a short notice and an **Ask for access** form (optional scrubbed reason, max 300 characters). Requests are stored in `portal_access_requests` (report DB when configured, else `access-requests.sqlite` on the portal data volume), limited to one open request per person and item, and rate limited. People see request status in **My access**; administrators see **Access requests** at **Admin > Access** with **Open grant screen**, **Mark done**, and **Decline**. Access requests never grant anything themselves.

Open **What is sent** to check the question and evidence. The portal reads the published HTML, applying your selected row numbers and filters. A notice identifies shortened evidence. Each question uses the current page independently. ACT reports progress while it works. The panel reveals the completed answer in chunks.

ACT can be wrong. Check a citation such as [R12] or [S:tap] to jump to the source. Readers can ask about pages they can open. Report writers can save a masked note to the run for other readers. The portal checks Edit on owning pages that support it. For reports with no such grant it checks portal runner or administrator rights.

## Container evidence

With no container open, ACT reads the visible host summaries and container rows from the inventory database. Expand a host or choose Show all to include more rows. Open a container for [S:container] with its host, owner, ID, image, state, health, restarts, ports, times, stack, pod and available warnings.

For [S:logs] or [S:inspect], keep that pane open. The portal retrieves the displayed job’s artifact only after checking job visibility, template, action, host, owner and container ID. If the panel says “logs not loaded - open Logs first”, load the output and wait for the job to finish. **What is sent** shows the cleaned evidence and a notice when older log lines are dropped to fit the budget. The same masking, Stop and history controls apply. Disabling ACT or denying Containers access also blocks questions and history.

## Demands

**Ask ACT** in the top bar of Demands answers VMware questions only and never reads a demand (1.188.0). For the demand itself use **ACT review**. It reads the demand's fields, ServiceNow snapshot, TAP, Discussion and attachment text with the same scrubbing and masking - see [ACT review](PORTAL_DEMANDS.md#attachment-text-for-act-review).

## Data handling

The portal replaces recognized sensitive values with `[removed]`. For example, `Authorization: Basic placeholder` becomes `Authorization: [removed]`. A sensitive field with `:` or `=`, or a command option such as `--password value`, hides the rest of that line. In JSON, the scrub replaces the individual string or scalar. It also checks for email addresses, phone numbers, SSNs, ten-digit EDIPIs near a label or in a certificate name, and payment card numbers that pass the Luhn check.

By default it also substitutes aliases for recognized hosts, FQDNs, IP addresses and people. The alias map exists only for this request and restores names in the live answer. ACT applies its own pseudonymization after the portal preview. Hostnames, IP addresses and person names may go to the model under the site rule. PII and PHI must never go to it.

History shows masked questions and answers for your account and this page, plus saved notes for the report. It shows the latest 50 entries. The portal stores the masked question, hashed viewer and page identifiers, time, model, outcome, duration and answer length in the audit table. The history table holds masked answers, votes and saved flags. Neither table retains page evidence or alias maps.

Tables get a stricter rule. A Word table (the TAP or any .docx attachment) that mentions a password, token, key or other secret is withheld whole, and the rest of the document is sent. A spreadsheet, CSV or TSV attachment with such a column (for example `Password`, `Key`, `Encryption Key` or `apiKey`) is withheld whole. **What is sent** shows the file as withheld.

### What the scrub does not catch

The scrub is pattern-based and best effort. It can miss

- A value followed by its label, such as `12/31/1980 (DOB)`.
- A value on the line below its label, such as an address below `Home address:`.
- Free-text health or personal details without a label.
- A password or diagnosis after its label with no `:` or `=` (`password hunter2`): without the separator it reads like the log line `Failed password for root`. Birth dates and ID numbers after their label are removed even without a separator.

Open **What is sent** before sending. Check both the question and the evidence yourself. If either contains credentials, PII or PHI, remove the sensitive material or skip the request.

## Setup

1. Set the site ACT provider, model and URL settings as for other ACT jobs. Set `site_act_enabled: false` to hide Ask ACT and refuse requests on sites without GenAI.
2. With a report database, grant the portal login SELECT, CREATE, INSERT and ALTER (for first-run column migration on existing MySQL 8.4 tables: `req_pages`, `read_at`, `cards_json`) on `ask_act_log`, SELECT, CREATE, INSERT, UPDATE and ALTER on `ask_act_history`, and SELECT, CREATE, INSERT and UPDATE on `portal_access_requests`. The portal creates all three on first use. Without that database the portal keeps Ask ACT history in `ask-act.sqlite` and access requests in `access-requests.sqlite` on its data volume.
3. Run **AAP - set up job templates**. Attach the **ACT model key** credential to **Site portal - deploy** and run the deploy. The portal receives the key through the Podman secret `site-portal-act-key`. Run the deploy again after changing settings. After a new key alone, run **Site portal - refresh ACT key**.

| Setting | Default | Effect |
| --- | --- | --- |
| `portal_ask_act_pseudonymize` | true | Set false to skip portal name masking only. PII removal and ACT pseudonymization remain on. |
| `portal_ask_act_parallel` | 4 | Concurrent requests per portal process |
| `portal_ask_act_per_user` | 2 | Concurrent requests per viewer |
| `portal_ask_act_max_chars` | 120000 | Maximum page evidence in characters |
| `portal_ask_act_timeout` | 180 | Seconds allowed for ACT |
| `portal_ask_act_room_mem_pct` | 90 | Max cluster memory % with one host down for "has room" answers |
| `portal_ask_act_room_cpu_pct` | 85 | Max cluster CPU % with one host down for "has room" answers |

## When the key expires

1. Update the **ACT model key** credential in AAP with the new key.
2. Run **Site portal - refresh ACT key** (with Check first if you want to confirm it reports **would update** or **unchanged**). It replaces only `site-portal-act-key`, restarts `site-portal-app.service`, and waits for `/healthz`.

Other AAP jobs that use ACT read the credential at launch and need nothing else. If your site still uses the standalone VMware ask page, run **VMware ask - deploy** as well.

## Troubleshooting

When ACT is busy, stop another question or retry after one finishes.

### SA-ASK-01

The portal has no key. Attach the model key for the configured provider and redeploy.

### SA-ASK-02

ACT could not reach the model or read a usable answer. Check model availability, provider URL, portal certificate trust and key. If the key expired, see [When the key expires](#when-the-key-expires).

### SA-ASK-03

The model timed out. Select fewer rows or shorten the question.

### SA-ASK-04

The request was stopped. Send again to restart.

### SA-ASK-05

The stream was interrupted. Check the portal connection and retry.

### SA-ASK-06

History is unavailable. Check the database grants (`ask_act_log` and `ask_act_history`: from 1.191.0 on also ALTER, for three new columns) and portal data storage.

### SA-ASK-07

The report changed. Reload it to ask about the new run.

### SA-ASK-08

The portal could not read the page. Check the report file or Demands store.

### SA-ASK-09

ACT is turned off (`site_act_enabled: false`). Enable `site_act_enabled` and run **Site portal - deploy** before refreshing the key.

### SA-ASK-10

No ACT model key was found in the credential for the configured provider (or `site_act_provider` is not recognized). Update the **ACT model key** credential and rerun **Site portal - refresh ACT key**. Nothing was changed and the deployed secret is kept.

### SA-ASK-11

The portal unit file or `site-portal-act-key` secret is not deployed on this host. Run **Site portal - deploy** first.

### SA-ASK-12

The deployed portal unit does not carry `Secret=site-portal-act-key,type=env,target=<env>` for the configured provider. Run **Site portal - deploy** once so the unit receives the secret.

### SA-ASK-13

A vCenter did not answer during the live read. Ask ACT shows the last good rows greyed out with their read time in the site time zone (`report_time_zone`). Check vCenter reachability and the portal's live collector status on **VI & NetApp**.

### SA-ASK-14

The portal has no vCenter read yet, so nothing was checked. This is not a "none found". Wait a minute after a deploy, then check on **VI & NetApp** that a vCenter is set up and answers.
