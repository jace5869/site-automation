# Ticket insights in the site portal

Open **Operations → Ticket insights** at `/portal/insights`. The page reads the last saved snapshots. The [static report](SERVICENOW_INSIGHTS.md), email and workbook still come from the same job.

## To set up

**Upgrading to 1.184.0** — Run **ServiceNow - ticket insights** once in full mode after the update. Then run **Site portal - deploy**. Older snapshots still supply Overview and Action queue.

1. Attach the **Report database** writer credential to **ServiceNow - ticket insights** and set `servicenow_insights_db: true`. Leave `servicenow_insights_db_create: true` for the first run or upgrade. The writer needs CREATE and ALTER for the new tables, columns and indexes. See [Report database](REPORT_DATABASE.md).
2. Run the job once in full mode. Schedule full runs daily. A backfill supplies monthly history only.
3. Remove the hourly schedule from **ServiceNow - ticket insights**. Use [the separate hourly template](SERVICENOW_INSIGHTS.md#hourly-refresh) **ServiceNow - ticket insights (about to breach)** every hour during working hours Monday through Friday, Berlin time. Match the groups, database writer and database settings. Use `report_time_zone: Europe/Berlin` on both templates. The hourly queue refresh can run while the daily report is still running.
4. Run **Site portal - deploy** with the **Report database** reader credential. The default `portal_insights: true` enables the page when the reader can see the insights tables. Set it to false to disable the page and API.
5. In **Admin → Page access**, grant **Ticket insights → View** to the intended groups. The first saved grant restricts both the page and its JSON immediately. Without grants, portal readers retain access unless all pages are enforced. Scope is a filter, not an access boundary.

**Refresh now** appears for people who can run the labelled **ServiceNow - ticket insights** template. It opens the usual confirmation form. The page checks again each minute while visible and idle. Reload after the job finishes to check immediately.

## Reading the numbers

- Press **/** or **Ctrl+K** to find any level by path. Stars and five recent choices stay in the browser. The link carries short node IDs and filters. Picker counts ignore the period and current scope.
- Overview counts incidents and requests opened during the selected report period. Completion and SLA figures include earlier arrivals completed in that period. Open now uses the full snapshot. Compare uses the previous period where the report read it.
- A measured ticket meets an SLA kind when none of that kind breached. Missing and excluded measurements stay out of the denominator. The target lines use 90% for response and 95% for resolution. The 12-month charts use monthly figures for the selected node. Ticket filters use the available ticket window instead. Gaps mean no measurement.
- Time to respond uses first assignment when read, otherwise the longest measured response SLA duration. Time to resolve uses opened to done in elapsed hours, incidents only - the report's own median. Time to respond uses the configured business hours (elapsed hours without a calendar). The median and nearest-rank p90 exclude missing times.
- Came back uses the report's caller and issue match within 14 days by default. Only the result flag is stored. Missing incident close codes are Unclassified. Unknown changes stay in the denominator. Open a card for the next level and priority breakdowns. Trends show weekly arrivals, completions, backlog and the average openings needed to break even.
- The queue ignores period and comparison. A ticket can have several reasons. Due soon uses `servicenow_insights_sla_risk_pct`. Untouched uses 5–9 or 10+ days since update. The hop limit excludes first assignment. Long hold uses measured time on hold beyond `servicenow_insights_awaiting_caller_days` business days. CSV exports the current page of up to 25 tickets. Links open ServiceNow under the reader's own login.
- **Performance** starts with response and resolution by priority and next-level unit. Select a group to narrow the page. A dashed line marks each target. Monthly rows use the ticket window available through the selected period end. The breached list counts completed tickets once, even when both clocks missed. The queue covers open breaches. Aging uses business days at period end. Changes and tasks have their own dates. Choosing Incident or Request excludes other record types.
- **Demand & improvement** shows categories, anonymous openers, issues and fixes, problem candidates, quality, requested items, assignment paths, close notes, automation estimates, article drafts, survey ratings and after-hours arrivals. With a complete window and no ticket filters, Who opens what uses the report’s member totals when available. Filtered views use openers of tickets assigned to the selected scope. A return arrow marks a repeated stop. The path expands to a finer level when all stops would collapse to one unit. Problem and hand-off comparisons can include other groups on the same cluster or route. ACT text comes from the full run. Each survey keeps its own scale.
- **Teams** compares child units, shows anonymous workload and ranks All-stars. The score counts resolved incidents and closed catalog and change tasks, with the configured discount for bare notes. Change tasks do not enter the median. Select a team on All-stars to see its board. The initial board uses the eligible team with the most completions.

## Data flow and privacy

Only the job reads ServiceNow. A full run writes the group tree, coded ticket measurements and queue together with the report figures. Breach mode reads active incidents and requested items, their running SLAs and hold times, and replaces only the queue and its run record. Queue replacement is transactional per instance. The portal uses the existing `site-portal-reportdb` secret and SELECT access as `report_reader`. It selects the latest full run and that source's queue, caches by run and filters for 60 seconds and serves `/portal/api/insights/view`. The browser receives aggregated report sections and paged lists. The server applies the report model to the projected records and caches results for 60 seconds by run and filter selection.

The separate `insights_detail` snapshot contains coded measurements, report labels, numeric survey answers and run-local references for configuration items and people. Close notes contribute grades and grouping keys only. ACT fixes and knowledge drafts are masked when excerpt masking is enabled and their text is omitted otherwise. Names appear only on All-stars for people listed by the team reports. Set `servicenow_insights_portal_people: false` and rerun in full to omit that lookup and board. The queue assignee switch is independent.

The ticket store excludes descriptions, notes, people and CIs. The separate queue can contain a masked excerpt of up to 100 characters only with `servicenow_insights_excerpt_mask: true`. False omits the excerpt entirely. Masking depends on the report's known names and patterns. Assignees are absent unless `servicenow_insights_portal_queue_assignee: true`. Changing either setting takes effect on the next queue write. Exported CSVs retain their contents.

## Troubleshooting

Find the **Ticket insights** line in **Site portal - deploy**. Portal admins can also open `/portal/insights` or `/portal/api/insights/view` for the current reason. After a missing table or read failure, the portal retries on the first request after five minutes. Reload to see the menu.

| Code | What to check |
|---|---|
| SA-PINS-01 | **on** means the reader can select `insights_org`. If the menu is missing, check **Ticket insights → View**. If there is no full snapshot, check the writer credential and job history. A run cut at the record limit can create the tables but leaves any previous snapshot in place. Raise `servicenow_insights_max_records` or lower `servicenow_insights_months` and rerun in full mode. |
| SA-PINS-02 | **off - report_reader cannot read insights_org**. Check the reader login, TLS, database name and SELECT grants on the insights tables. |
| SA-PINS-03 | Read time is older than portal_insights_stale_hours (26) or portal_insights_queue_stale_hours (2). Check the corresponding schedule and job status. |
| SA-PINS-04 | Active ticket read failed or hit the record cap. Check the job, group selection and servicenow_insights_max_records. The previous queue remains visible. |
| SA-PINS-05 | **waiting - insights_org missing**. Run **ServiceNow - ticket insights** in full mode with table creation enabled. If tables are managed manually, apply the Portal upgrade in [REPORT_DATABASE.md](REPORT_DATABASE.md#portal-upgrade), check report_reader SELECT grants and run the full report. |
| SA-PINS-06 | Running SLAs not measured. Check task_sla read access and the read cap before interpreting the queue. |
| SA-PINS-07 | **off - no Report database credential**. Attach the reader credential to **Site portal - deploy**, check that `portal_report_db` is enabled or auto and redeploy. |
| SA-PINS-08 | **off - portal_insights or servicenow_insights_db false**. Enable both settings and redeploy. |
