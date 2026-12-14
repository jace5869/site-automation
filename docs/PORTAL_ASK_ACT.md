# Ask ACT

Open Containers, a report run or a Demands sheet and choose **Ask ACT** or press **Alt+A**. Choose a prompt or type a question. Enter sends it and Shift+Enter adds a line. The portal runs ACT directly without launching an AAP job. Stop ends the current request.

Open **What is sent** to check the question and evidence. The portal reads the published HTML, applying your selected row numbers and filters. A notice identifies shortened evidence. Each question uses the current page independently. ACT reports progress while it works. The panel reveals the completed answer in chunks.

ACT can be wrong. Check a citation such as [R12] or [S:tap] to jump to the source. Readers can ask about pages they can open. A demand writer can quote an answer into Discussion, edit it and post it. Report writers can save a masked note to the run for other readers. The portal checks Edit on owning pages that support it. For reports with no such grant it checks portal runner or administrator rights.

## Container evidence

With no container open, ACT reads the visible host summaries and container rows from the inventory database. Expand a host or choose Show all to include more rows. Open a container for [S:container] with its host, owner, ID, image, state, health, restarts, ports, times, stack, pod and available warnings.

For [S:logs] or [S:inspect], keep that pane open. The portal retrieves the displayed job’s artifact only after checking job visibility, template, action, host, owner and container ID. If the panel says “logs not loaded - open Logs first”, load the output and wait for the job to finish. **What is sent** shows the cleaned evidence and a notice when older log lines are dropped to fit the budget. The same masking, Stop and history controls apply. Disabling ACT or denying Containers access also blocks questions and history.

## Demand evidence

The portal uses the same access check as the demand sheet. Within the configured character limit it sends portal fields and the entire ServiceNow snapshot (including extra fields), extracted TAP text, the latest review draft, Discussion from newest to oldest, then attachment text. TAP-like files, Word documents and PDFs come first, followed by other files and then spreadsheets. Within each group the newest uploads come first.

**What is sent** lists every ServiceNow and portal attachment, including Discussion uploads. Check for **sent**, **shortened** (characters included out of the cleaned text), **left out (budget)**, **not read yet**, **no text (scanned/picture)**, **unsupported**, **too big** or **failed**. The list is for you. Only the evidence below it goes to ACT. Each included file has a source ID, name, origin and label. Click a citation such as [S:file-12] to open Artifacts, clear the label filter and highlight that attachment.

The [demand sync job](PORTAL_DEMANDS.md#attachment-text-for-ask-act) extracts text in the execution environment. Give the job login SELECT, INSERT, UPDATE, CREATE and DELETE on `site_reports.demand_attachment_text` and the portal login SELECT. New uploads wait for sync, which processes up to `demands_text_per_run` files (default 50). The portal scrubs and masks cached text the same way it handles other evidence.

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
2. With a report database, grant the portal login SELECT, CREATE and INSERT on `ask_act_log` and SELECT, CREATE, INSERT and UPDATE on `ask_act_history`. The portal creates both on first use. Without that database the portal keeps these tables in `ask-act.sqlite` on its data volume.
3. Run **AAP - set up job templates**. Attach the **ACT model key** credential to **Site portal - deploy** and run the deploy. The portal receives the key through the Podman secret `site-portal-act-key`. Run the deploy again after changing the credential or settings.

| Setting | Default | Effect |
| --- | --- | --- |
| `portal_ask_act_pseudonymize` | true | Set false to skip portal name masking only. PII removal and ACT pseudonymization remain on. |
| `portal_ask_act_parallel` | 4 | Concurrent requests per portal process |
| `portal_ask_act_per_user` | 2 | Concurrent requests per viewer |
| `portal_ask_act_max_chars` | 120000 | Maximum page evidence in characters |
| `portal_ask_act_timeout` | 180 | Seconds allowed for ACT |

## Troubleshooting

When ACT is busy, stop another question or retry after one finishes.

### SA-ASK-01

The portal has no key. Attach the model key for the configured provider and redeploy.

### SA-ASK-02

ACT could not reach the model or read a usable answer. Check model availability, provider URL, portal certificate trust and key.

### SA-ASK-03

The model timed out. Select fewer rows or shorten the question.

### SA-ASK-04

The request was stopped. Send again to restart.

### SA-ASK-05

The stream was interrupted. Check the portal connection and retry.

### SA-ASK-06

History is unavailable. Check database grants and portal data storage.

### SA-ASK-07

The report changed. Reload it to ask about the new run.

### SA-ASK-08

The portal could not read the page. Check the report file or Demands store.
