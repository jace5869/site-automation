# The report database (ticket insights' history)

The report database keeps the ticket insights' figures from run to run. Each site's, unit's and team's page then shows
how they moved, month by month, in a **Trends** section. ServiceNow remains the system of record. The [portal page](PORTAL_INSIGHTS.md) reads coded ticket data and a separate action queue.

It is MySQL 8.4 LTS in its own podman container, `report-db`, on the STIG Manager host, apart from STIG Manager's own
database. Since 1.159.1 it can be MySQL 8.0 or MariaDB 10.5 or newer instead (*On MariaDB*, below).
Ticket insights is its first user (1.13.0). *NetApp ONTAP - capacity trends* is the second (1.52.0, optional:
*The capacity trends' points*). Since 1.17.0 it also keeps each ticket's fields, so a run reads only what
changed (*The ticket store and the ACT cache*). Since 1.136.0 the jobs that ask ACT in batches can keep ACT's analyses
here (*ACT's answer cache*).
Since 1.96.0 it also keeps a copy of SolarWinds, so the reports need not ask SolarWinds each time (*The SolarWinds
snapshot*).

The VM outage review (1.116.1, *What else saw it*) uses the **Report database** credential with
`report_reader` on the outage watch template. It reads the SolarWinds snapshot job's latest successful
`sw_snapshot`, its `sw_vim_host`, `sw_link`, `sw_node` and `sw_alert_active` rows, and that Orion's
`sw_event` history. The AD report
writes `ad_run`, `ad_dc` and `ad_link`. When present, `sw_interface` supplies the port caption and snapshot state,
and `ad_dc` supplies the AD site label. The review reads these in one read-only transaction for the outage window.
Log Analyzer syslog comes directly from the matching Orion with the **SolarWinds (read-only)** credential.
Traps have no source. The application snapshot (`sw_app`) has no window history.

## What it keeps

The figures, per run and per org node (All, each site, each unit at any depth, each team, and the split's two halves).
Since 1.17.0 also each ticket's fields and ACT's grouping (*The ticket store and the ACT cache*).
The table below describes the figures, ticket store and grouping cache. The [portal tables](#portal-upgrade)
separately hold masked excerpts, optional queue assignees and the All-stars name lookup.

| Kept | Never kept |
|---|---|
| Counts: incidents, requested items, changes, problems, resolved, open, open over 30 days | A caller, an assignee, anyone's name |
| Percentages: SLA met, response met, first contact, reopened, hops, hand-offs, ping-pong, ticket quality, after hours | A short description, a close note, a work note |
| Hours: median time to resolve, the average time in each state | ACT's fixes, knowledge drafts and summaries |
| Outcomes, categories and backlog age, with their names | The workload table (it names people) |
| The hot CIs, with their names | A ticket's CI |
| Per ticket (1.17.0): its numbers, times, codes, flags and group | |
| ACT's short name for each issue, masked (1.17.0): the only text | |

Each run writes two kinds of rows:

- **The window**: the figures of the run's own window (for example the last 6 months).
- **Calendar months**: each whole calendar month inside the window, worked out by the same report. The month the
  window ends in is kept too, marked *so far*.

A month is keyed by the instance, the month and the org node. The newest run that holds a month replaces it, so a
weekly run, a monthly run and a 3-month window all fill the same points. Nothing is counted twice. A month *so far*
never replaces a complete month.

**The month just ended (1.68.2).** A short window (`servicenow_insights_days: 7` or `30`, or
`servicenow_insights_months: 1`) holds no whole month. Before 1.68.2 the month that just ended kept the last run's *so
far*: a few days, or a few hours on the 1st. Now the first run after a month ends reads that month once, the backfill's
way, and writes it complete:

- only when the database does not hold it complete and the run's own window does not hold it whole;
- the whole calendar month, nothing to compare, without the ticket store (one more read of one month);
- in the same write as the run's own months. The next runs find it complete and read nothing more.

The month just ended is the one before the report's own month: the month the window ends in, in `report_time_zone`. A
7-day run on the 15th writes no month of its own and still completes it. On Trends only a month still running when the
window ends can be *so far*. A month that has ended, held only *so far*, is a gap, said *not complete*. A window to
00:00 on the 1st has ended the month before (1.70.4).

The job output says `the month just ended, not held complete`, then the read. Not read (ServiceNow refused, records
cut): one warning line, and the next run tries again. A run with `servicenow_insights_until` set completes nothing.

## Set it up

The setup script [`tools/report-db-setup.sh`](../tools/report-db-setup.sh) does the host's part (steps 1 to 3). Copy it
to the host and run it as root, with the AAP execution nodes' addresses:

```bash
AAP_SOURCES="192.0.2.21 192.0.2.22" bash report-db-setup.sh
```

The image `localhost/mysql:8.4` must be on the host first. It is never pulled from Docker Hub (1.50.0):

- Load and tag it once, as [ENCLAVES.md](ENCLAVES.md#5-images-for-an-air-gapped-enclave) shows.
- Without it the script stops at step 2. Nothing is changed, and it prints the steps.
- `IMAGE=` names another image, such as your enclave's registry. `PULL=1` lets the script pull it from there.

It is safe to run again: each step checks first. What was tested:

- The 1.16.0 tester ran it on a test host, as root and rootless, twice.
- CI runs `bash -n`, ShellCheck, and the script against a podman that runs nothing (`tests/test_report_db_setup.py`).
- 1.50.0's image step ran with rootless podman 5.8: a missing image, a loaded one, and `PULL=1` from a registry.

Every name below is the one it uses:

| What | Name |
|---|---|
| The container | `report-db` (MySQL 8.4), run by the Quadlet / systemd unit `report-db` |
| Its data | the host folder `/var/lib/report-db` |
| The root password | `/root/report-db.container.env` (read by the container, `--env-file`) |
| The accounts' passwords | `/root/report-db.env` (root only) |
| The port | **3309** on the host (3306 and 3307 may be the other databases there) |
| The database | `site_reports` |
| The accounts | `report_writer` and `report_reader` |

### On MariaDB, or MySQL 8.0 (1.159.1)

MySQL 8.4 stays the default. MySQL 8.0.13 or newer works the same way (`IMAGE=localhost/mysql:8.0`: the same collation
and login as 8.4; a missing image prints the `mysql:8.0` steps). MariaDB 10.5 or newer works too. Name its image:

```bash
IMAGE=localhost/mariadb:10.11 AAP_SOURCES="192.0.2.21 192.0.2.22" bash report-db-setup.sh
```

The image is never pulled. Bring it in once, as for MySQL. On a connected machine:

```bash
podman pull docker.io/library/mariadb:10.11
podman save -o mariadb-10.11.tar docker.io/library/mariadb:10.11
```

Copy `mariadb-10.11.tar` to the host, then as root:

```bash
podman load -i mariadb-10.11.tar
podman tag docker.io/library/mariadb:10.11 localhost/mariadb:10.11
```

**Supported images:** the official `docker.io/library/mysql` (8.0.13 or newer, 8.4) and `docker.io/library/mariadb`
(10.5 or newer), also copied under another name. Red Hat's (sclorg) images, such as `rhel9/mariadb-105` or
`rhel8/mysql-80`, run as user 27 with their data in `/var/lib/mysql/data`. They are not supported: the script stops
before it changes anything, with `SA-REPORTDB-01`. The portal's ZTA tracker needs MySQL 8.0.13 or newer
(`TEXT ... DEFAULT ('')`).

The script finds MariaDB from the image's name (or its labels). The server's own version then decides. `ENGINE=mariadb`
says it for an image whose name and labels do not. On MariaDB it uses:

| What | MySQL 8.4 | MariaDB |
|---|---|---|
| Collation | `utf8mb4_0900_ai_ci` | `utf8mb4_unicode_ci` (`0900` exists only from 11.4.5) |
| The accounts' login | `caching_sha2_password` | `mysql_native_password` (PyMySQL logs in with it, no RSA step) |
| The root password lines | `MYSQL_ROOT_PASSWORD=` | `MARIADB_ROOT_PASSWORD=` and `MYSQL_ROOT_PASSWORD=` (older 10.5 images read only that) |
| The client in the container | `mysql` | `mariadb` (11.x images have no `mysql`), else `mysql` |
| The health check | `mysqladmin ping` | `mariadb-admin ping` |

It prints the engine and version in step 4 and at the end, for example `MariaDB 10.11.9`. An older MariaDB than 10.5
stops before the accounts are made.

Run again, the script sets an account's password only when it makes the account. On MariaDB it sets the password again
when the login or password differs from `/root/report-db.env`. On MySQL it keeps an existing account's password, because
the stored password cannot be compared, and says so. To set it from the file by hand:
`ALTER USER 'report_writer'@'%' IDENTIFIED BY '<REPORT_WRITER_PASSWORD>';`

By hand on MariaDB, the accounts are made with the login said:

```sql
CREATE USER 'report_writer'@'%' IDENTIFIED VIA mysql_native_password USING PASSWORD('A-WRITER-PASSWORD');
CREATE USER 'report_reader'@'%' IDENTIFIED VIA mysql_native_password USING PASSWORD('A-READER-PASSWORD');
```

The grants are the same as for MySQL. In the container, the client is `mariadb`: `podman exec -it report-db mariadb -uroot -p`.

What was tested (1.159.1): the script, the writers and the portal's readers on `mariadb:10.6` (10.6.28),
`mariadb:11` (11.8.9), `mysql:8.0` (8.0.46) and `mysql:8.4`. MariaDB 10.5 was checked by reading the SQL only (no 10.5 image was at hand).
The SolarWinds snapshot's IPv6 lookup no longer uses `JSON_TABLE` (MariaDB has it only from 10.6).

The commands under each step are what the script does, for doing it by hand.

1. **The container.** On the STIG Manager host, as root. `/root/report-db.container.env` holds one line,
   `MYSQL_ROOT_PASSWORD=...`, and is readable by root only.

   ```bash
   mkdir -p /var/lib/report-db
   podman run -d --name report-db --pull=never -p 3309:3306 \
     -v /var/lib/report-db:/var/lib/mysql:Z \
     --env-file /root/report-db.container.env \
     -e MYSQL_DATABASE=site_reports \
     localhost/mysql:8.4
   ```

   The image comes from the host itself, never from Docker Hub (1.50.0). Load and tag it once:
   [ENCLAVES.md](ENCLAVES.md#5-images-for-an-air-gapped-enclave). Without it the script stops before it changes
   anything, and prints the steps.

   The script runs the same container as the systemd unit `report-db`, so it starts with the host. Check it:

   ```bash
   systemctl status report-db
   podman ps --filter name=report-db
   ```

2. **The firewall.** Open 3309 to the AAP execution nodes only, one rule per node:

   ```bash
   firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.0.2.21 port port=3309 protocol=tcp accept'
   firewall-cmd --reload
   podman network reload --all
   ```

   - A firewalld reload can drop the rules podman made for every container's network on the host, not only this one.
     `podman network reload --all` puts them back. Nothing is stopped or restarted.
   - The source takes addresses, not names: firewalld says `INVALID_ADDR` for a name. The script's `AAP_SOURCES` looks a
     name up for you.

3. **The two accounts.** In the container (`podman exec -it report-db mysql -uroot -p`):

   ```sql
   CREATE USER 'report_writer'@'%' IDENTIFIED BY 'A-WRITER-PASSWORD';
   GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, CREATE VIEW, SHOW VIEW
     ON site_reports.* TO 'report_writer'@'%';
   CREATE USER 'report_reader'@'%' IDENTIFIED BY 'A-READER-PASSWORD';
   GRANT SELECT, SHOW VIEW ON site_reports.* TO 'report_reader'@'%';
   ```

   - **report_writer**: the job's account. It makes the tables and views on the first run, then adds and replaces rows.
     DELETE is needed because a newer run replaces a month's rows.
   - **report_reader**: the read-only account for reports (including the VM outage review), the portal and dashboards.

   Both use MySQL 8.4's default login, `caching_sha2_password`. The script keeps their passwords in `/root/report-db.env`.

4. **The credential.** In AAP, create the credential type **Report database** from
   `aap/credential_types/report_database.yml`. Then create a credential of that type:

   | Field | Value |
   |---|---|
   | Database host | the STIG Manager host's name |
   | Port | 3309 |
   | Database | site_reports |
   | User | report_writer |
   | Password | the writer's password |
   | Use TLS | off (see *TLS* below) |

   Attach it to the ticket insights job template.

5. **Turn it on.** Add to the template's Variables (or `all.yml`):

   ```yaml
   servicenow_insights_db: true
   ```

   The first run makes the tables and views. From the second month on, the pages draw lines.

6. **Fill the past months, once.** Launch the template once more, as a separate launch:

   ```yaml
   servicenow_insights_backfill_months: 12
   ```

   Leave the Limit empty. See *The backfill* below.

## The backfill

`servicenow_insights_backfill_months: 12` reads the last 12 whole calendar months from ServiceNow, once. It works out
each month with the report's own rules and writes it. Then the job stops:

- no ACT, no email, no pages;
- the job output shows each month as it is written, then a summary: months written and tickets per month.

It is safe to run twice: each month replaces what was there. A month the normal runs already wrote is replaced by the
backfill's figures, which are the same.

**How long it takes.** Almost all of it is the read from ServiceNow: as long as a normal run's read of the same months,
without the window before. Working out the months is quick. Measured on the test site, scaled up:

| Records read | Working out the months |
|---|---|
| 2,250 | under 1 second |
| 22,500 | about 5 seconds |
| 100,000 | about 25 seconds (estimated, it grows in step) |

The job prints each month as it is written, so you can follow it.

A table cut inside the window at `servicenow_insights_max_records` (1.16.0): every month can be short, so the backfill
writes nothing, and says so. Raise the cap for the backfill launch and run it again.

**After 1.68.2.** Months that ended before 1.68.2 and were held only *so far* show as gaps (*On the pages*). Run the
backfill once (`servicenow_insights_backfill_months: 12`) to work them out whole.

## Is it writing?

Three ways to know (1.15.0).

**1. The job's last line.** Every ticket insights run ends with it. After a write, the job reads the database back with a
SELECT, so the counts are what the database holds, not what was sent:

```text
Report database db.yoursite.mil:3309/site_reports: written - run 41, 2 months (2026-10, 2026-11 (so far)), 4,210 figures;
the database now holds 38 runs, first month 2025-11, last month 2026-11
```

When nothing was written, the same line says why:

- `NOT written - servicenow_insights_db is false`;
- `NOT written - no Report database credential on the job template`;
- `NOT written - not reached or refused: ...` (down, the firewall, a wrong password);
- `NOT written - refused: ...` (the write itself failed, e.g. a grant missing);
- `NOT written - Check mode`;
- `NOT written - the records were cut (servicenow_insights_max_records): an incomplete run is never written` (1.16.0: the
  window itself was cut, so every month can be short; the rows already there stay as they were).

A backfill ends with the same line. The pages say it too, under *How this was made*, without the host.

**2. The check launch.** It needs no ServiceNow read and writes nothing. Launch the ticket insights template with this
extra variable:

```yaml
servicenow_insights_db_check: true
```

It connects with the template's Report database credential, then stops. The `report_reader` account works too. It prints:

```text
Report database db.yoursite.mil:3309/site_reports: reached - MySQL 8.4.3, TLS none, as report_writer@% (may write)
Tables and views: all 15 there, schema version 1; portal tables: 3 of 3
Held: sn.yoursite.mil, period month - 13 runs, 13 months (12 complete), 2025-11 to 2026-11, newest written 2026-11-01 06:04:12 UTC
Held: sn.yoursite.mil, period 6m - 25 runs, 13 months (12 complete), 2025-11 to 2026-11, newest written 2026-11-01 06:04:12 UTC
```

Not reached, the job fails with the reason.

**3. By hand, on the STIG Manager host:**

```bash
podman exec -it report-db mysql -ureport_reader -p site_reports \
  -e "SELECT source, period, month, period_end, partial FROM insights_v_latest_run"
```

It shows the newest run per instance and period. The newest write's time is in `insights_run`:
`SELECT MAX(written_at) FROM insights_run`.

## On the pages

Each page has a **Trends** section after *At a glance*:

- **Service levels**: SLA met and response met, in %. First contact too, with `servicenow_insights_first_contact: true`
  (1.68.2; off by default, always stored).
- **Volume**: incidents opened each month, and open at its end.
- **The months as a table**, with the median time to resolve and reopened.

`servicenow_insights_trend_metrics` (1.68.2) picks the lines and table columns: `sla_met_pct`, `response_met_pct`,
`fcr_pct`, `incidents`, `backlog`, `median_resolve_h`, `reopen_pct`. `[]` (the default) shows all of them. Another name
stops the job with the list.

What it shows depends on the months kept:

- **No month yet**: no section.
- **1 month**: its figures, and "1 month so far: the line starts next month".
- **2 to 11 months**: the lines, titled "N months so far".
- **12 months**: "the last 12 months".

A month with no value is a gap in the line, never a 0. The tooltip says why:

| Tooltip | Meaning |
|---|---|
| *no run* | No run holds the month. |
| *not measured* | A run holds the month, without this figure (no response SLA done that month). |
| *none yet* | The month so far, nothing done yet. |
| *not complete* | The month ended but is held only *so far* (1.68.2). The table says *not complete* too. |

The month so far is drawn dashed. The pages are static. They never ask the database anything: the job reads it and
draws the lines into each page.

## The tables and views

| Name | What it holds |
|---|---|
| `insights_run` | One row per run: the instance, the period (`6m`, `30d`, or `month`), the window, the month, `partial` (the month so far) |
| `insights_node` | One row per run and org node: its label, level, depth (0 = All), parent, and six main figures as columns |
| `insights_figure` | Every figure: run, node, metric, item (an outcome, category, backlog-age bucket or CI; empty for a plain figure), value |
| `insights_org` | Per full run, the group ID, short node ID, label, parent, depth, site and history key |
| `insights_detail` | Full report inputs for the portal, replaced together per source. Part zero stores the counting rules and lookup data. Other parts contain up to 250 projected records each. |
| `insights_queue` | Current open tickets with reasons per source. Read time and measurement flags come from insights_run. Masked excerpt only with excerpt masking enabled. Assignee only by explicit opt-in. |
| `insights_ticket` | 1.17.0: one row per ticket - its fields less its text, people and CI, and its follow-up reads (*The ticket store*) |
| `insights_act_class` | 1.17.0: each description's issue, the description as a hash (*The ACT cache*) |
| `insights_act_issue` | 1.17.0: each issue's number, name (masked), kind and self-service (*The ACT cache*) |
| `schema_version` | The schema's version, per component (`servicenow_insights`: 1; `ontap_capacity`: 1; 1.58.0 `stig_scorecard`: 3 since 1.68.0; 1.63.0 `ad_repl`: 1; 1.65.0 `vm_heat`: 1; 1.101.2 `ad_run`: 4; 1.118.8 `vm_watch_email`: 1) |
| `ontap_capacity_point` | 1.52.0: the capacity trends' points (*The capacity trends' points*) |
| `stig_scorecard_point` | 1.58.0: one row per run and STIG Manager collection - its open findings (*The STIG scorecard's points*) |
| `stig_scorecard_platform` | 1.67.0: one row per run, collection and platform - its assets and open findings (*The STIG scorecard's points*) |
| `stig_scorecard_host` | 1.68.0: one row per run, collection, host and platform - its CAT I, II and III open (*The STIG scorecard's points*) |
| `ad_repl_point` | 1.63.0: one row per run and AD site - its worst replication age (*The replication trend's points*) |
| `ad_run`, `ad_dc`, `ad_link` | 1.101.2: each AD run, its DCs and its replication links, for the portal's live AD page (*The AD runs for the portal*) |
| `vm_heat_point` | 1.65.0: one row per run and cluster - its CPU and memory used; the hosts not OK (*The heat grid's points*) |
| `vm_metric_aria_day` | [Aria VM history](#aria-vm-history) by vCenter, VM and UTC day at five-minute intervals |
| `vm_metric_day` | [VM performance history](#vm-performance-history) by vCenter, VM, UTC day and interval |
| `vm_rightsize_result`, `vm_rightsize_run` | [VM right-sizing results](#vm-right-sizing-results) and last full run per vCenter |
| `vm_watch_email_state` | 1.118.8: one row per outage watch template - its last email (*The outage watch's last email*) |
| `insights_v_service`, `_volume`, `_process`, `_lifecycle`, `_quality` | A row per run and node, a column per figure of that set |
| `insights_v_labelled` | The figures with an item: outcomes, categories, backlog age, hot CIs |
| `insights_v_month_run` | The newest run of each month, per instance and period |
| `insights_v_latest_run` | The newest run, per instance and period |

New figures in later releases are new metric names in `insights_figure`. They need no change to the tables.

### The survey figures (1.16.0)

`survey_avg` is the headline survey's average on its scale (docs/SERVICENOW_INSIGHTS.md, *Satisfaction*). Two figures
come with it, in `insights_figure` only (in no view):

| Figure | What it holds |
|---|---|
| `survey_scale_max` | the top of that average's scale (4 for 1 to 4) |
| `survey_questions` | how many rating questions were read |

Rows written before 1.16.0 have no `survey_scale_max`. Their `survey_avg` may mix questions on different scales, so
nothing draws them. They are not rewritten. To see those months:

```sql
SELECT r.month, f.node, f.value FROM insights_figure f JOIN insights_run r ON r.run_id = f.run_id
WHERE f.metric = 'survey_avg' AND NOT EXISTS (SELECT 1 FROM insights_figure g WHERE g.run_id = f.run_id
  AND g.node = f.node AND g.variant = f.variant AND g.metric = 'survey_scale_max');
```

To replace them, run the backfill again (*The backfill*): it writes each month with the fix.

## The ticket store and the ACT cache (1.17.0)

With `servicenow_insights_db: true`, the database also keeps each ticket's fields and ACT's grouping. A run then reads in
full only the tickets that changed. The pages, the email and the workbook are the same as a full read's.

### How a run reads

1. **The light read.** The report's own query, with only these fields: `sys_id`, `sys_updated_on`, `opened_at`, the
   short description, the close notes, the people and the CI. Also the names ServiceNow shows, which can change without
   `sys_updated_on` moving: the group, state, priority, category, subcategory, close code, hold reason, impact, urgency,
   catalog item and change type. The same cap as before (*More records than the cap*).
2. **Unchanged tickets** (the same `sys_updated_on` as the database holds) come from the database, with this run's text,
   people and CI from step 1.
3. **New or changed tickets** are read in full, by `sys_id`.
4. **The follow-up reads** (task_sla, the state metric, the hand-off paths, first assigned) are made for the changed
   tickets and every open one. A closed, unchanged ticket's come from the database.

A deleted ticket, or one moved to a group the report does not read, is not in step 1, so it drops out by itself. A
renamed group shows its new name on the next run: step 1 reads it.

A run whose window was cut by the cap keeps no ticket. A cut in the window before only keeps the tickets read: they
are full reads.

The job's last lines and *How this was made* say how the tickets were read:

```text
Tickets: 2,253 - 4 read from ServiceNow (new or changed), 2,249 from the report database; 4 written to the report database in 0 s.
```

### The first run

The first run after the upgrade reads everything, as before, and fills the store. It takes as long as a run of 1.16.0,
plus the write: 1 s or less for 2,253 tickets in the tests. The second run shows the gain.

### What is stored per ticket

`insights_ticket`, one row per ticket:

| Kept | Never kept |
|---|---|
| Number, table | The short description, the close notes, the work notes |
| Opened, resolved, closed and done times; `sys_updated_on` | The caller, the assignee, the resolver, anyone's name or sys_id |
| The assignment group's sys_id (new in 1.17.0: per ticket) | The CI |
| Reassignment and reopen counts, Made SLA, active | The names ServiceNow shows: the group's, the state's, the priority's, the category's ... |
| The parent, problem and caused-by numbers | |
| Portal run and node IDs, snapshot dates, priority, type, state code, category value, VIP flag | Ticket text, people and CI remain excluded |
| Response and resolution met, missed or NULL, hours, hold flag, hops, repeat flag and outcome | |
| Its SLAs (name, stage, breached, percent), state times, hand-off path, first assigned | |

The hand-off path is kept as sys_audit gives it: the groups' sys_ids and times. The metric `Assignment Group` gives the
names it recorded.

A row is deleted 800 days after its ticket was done. A ticket deleted in ServiceNow, or moved out of the report while
open, has no done time: its row is deleted 800 days after its last update. Both deletes happen on a run that writes
tickets. A cut run deletes nothing.

### Portal upgrade

From 1.184.0 run **ServiceNow - ticket insights** once in full mode after the update, then **Site portal - deploy**.
The writer creates `insights_detail` alongside the original two portal tables and adds missing snapshot columns
and indexes with ALTER. Grant the reader SELECT on all three. Full writes replace the detail for one source
transactionally. Hourly writes leave it intact. The detail uses run-local references for people, notes and
configuration items. All-stars names are included by default. Set `servicenow_insights_portal_people: false`
before the full run to omit the name lookup. Masked ACT fixes and draft excerpts require excerpt masking.
No raw notes, descriptions, survey comments or caller names are needed for the calculations.
The run row gains portal_meta for the report periods, time zone and measurement flags. Hourly queue runs use period
`queue`. The separate queue can hold masked excerpts and optional assignees as described in [Portal privacy](PORTAL_INSIGHTS.md#data-flow-and-privacy).

The database check counts the 15 report tables and views separately from the three optional portal tables.
For example, `portal tables: 2 of 3, missing: insights_queue` means the queue still needs to be created.
If the writer lacks grants or `servicenow_insights_db_create: false` prevents an upgrade, the job warns once
for the portal. The report still writes figures and uses the ticket store when its tables exist.

With automatic creation enabled, grant the writer `CREATE, ALTER, INDEX` on `site_reports.*` in addition to
its read and write grants. For a manual upgrade, use *Making the tables by hand* below for any missing
tables (including `insights_org`, `insights_detail` and `insights_queue`). Run each ALTER below only if its first column is
absent from an existing table. Then run the full report.

```sql
ALTER TABLE insights_run ADD portal_meta JSON;
ALTER TABLE insights_queue ADD last_update DATETIME, ADD hold_reason VARCHAR(190);
ALTER TABLE insights_ticket
  ADD portal_run BIGINT UNSIGNED,
  ADD snapshot_open DATETIME,
  ADD snapshot_done DATETIME,
  ADD last_update DATETIME,
  ADD node_id VARCHAR(20),
  ADD ticket_type VARCHAR(12),
  ADD priority TINYINT,
  ADD state_code VARCHAR(40),
  ADD category VARCHAR(190),
  ADD vip TINYINT,
  ADD response TINYINT,
  ADD resolution TINYINT,
  ADD respond_h DOUBLE,
  ADD resolve_h DOUBLE,
  ADD on_hold TINYINT,
  ADD hops INT,
  ADD came_back TINYINT,
  ADD outcome VARCHAR(80),
  ADD KEY by_scope (portal_run, node_id),
  ADD KEY by_filter (portal_run, ticket_type, priority, state_code, category),
  ADD KEY by_sla (portal_run, response, resolution);
```

### The ACT cache

| Table | What it holds |
|---|---|
| `insights_act_class` | Each description's issue: the description as a SHA-256 hash (never its words) and the issue's number |

The hash is a plain SHA-256. It cannot be turned back into the words. A reader holding a list of likely descriptions
could still confirm one by hashing it.

| `insights_act_issue` | Each issue: its number, **its name**, kind (incident or request), self-service |

**The issue's name is the only text in the grouping cache.** It is ACT's short name for an issue ("Printer offline / print
queue stuck"), never a ticket's own text. Before it is stored, the same mask as the page's replaces any name, host,
address or phone number in it with `[person]`, `[host]` and so on. It is at most 80 characters. A name that ACT invents
and that is not in the ServiceNow data cannot be masked: it is stored as ACT gave it.

Only new descriptions go to ACT. The fixes and knowledge drafts are asked every run: the grouping cache does not store them. Another
provider, model or grouping prompt starts the cache again. The model is the one the run uses, also when it comes from
site_act's default.

`servicenow_insights_act_cache_clear: true` replaces the cache only when ACT answered every grouping question. The old
rows are deleted and the new ones written in one transaction. When ACT fails during the run, the cache is kept as it
was, and the job says so:

```text
ACT cache: not cleared - ACT answered 2 of 5 grouping questions, so the cache is kept as it was. Launch with servicenow_insights_act_cache_clear: true again.
```

### The Automation backlog's drafts (1.81.0)

| Table | What it holds |
|---|---|
| `insights_act_text` | One draft of the *Automation backlog* per cluster: the SHA-256 of the cluster's tickets (their ids, whether and when they were done, their handoffs and the grade of their close note) and of the evidence text ACT was sent, and the draft as JSON - ACT's masked words (strategy, summary, problem, three phases), no ticket number, host or person |

A cluster that did not change is not asked again; a draft not written for 120 days (it is not read either), or made for another model or
prompt, is deleted. The table is made the first time it is needed (the writer needs CREATE, or `servicenow_insights_db_create`
true). It is not one of the three tables of *The ACT cache*: without it the figures and the ACT cache go on as before and
ACT is asked for the drafts every run. To make it by hand: `CREATE TABLE insights_act_text (source VARCHAR(190) NOT NULL, cache_key VARCHAR(190) NOT NULL, key_hash CHAR(64) NOT NULL, body TEXT NOT NULL, written_at DATETIME NOT NULL, PRIMARY KEY (source, cache_key, key_hash));`

### Turning it off, and removing it

| To | Do |
|---|---|
| Read everything once (e.g. after a ServiceNow restore) | Launch with `servicenow_insights_full_refresh: true` |
| Ask ACT everything again and replace the cache | Launch with `servicenow_insights_act_cache_clear: true` |
| Stop keeping tickets | `servicenow_insights_incremental: false` |
| Stop keeping ACT's grouping | `servicenow_insights_act_cache: false` |
| Remove what is kept | As root: `DELETE FROM insights_ticket; DELETE FROM insights_act_class; DELETE FROM insights_act_issue; DROP TABLE IF EXISTS insights_act_text;` |

### What it does not see

- A closed ticket's SLA or metric row changed without its `sys_updated_on` moving (an SLA recalculated after closing).
  The store keeps the old one. `servicenow_insights_full_refresh: true` reads it again.

### When the writer cannot make the tables

A database from 1.16.0 needs the three tables `insights_ticket`, `insights_act_issue` and `insights_act_class`. The
first run makes them when the writer has the CREATE grant. Without it, or with `servicenow_insights_db_create: false`:

- the figures are read and written as before;
- the ticket store and the ACT cache are off for that run;
- the job warns once, naming the three tables and the CREATE grant.

Make them once by hand, or grant the writer CREATE on the database. By hand: run only the three statements
`CREATE TABLE IF NOT EXISTS insights_ticket`, `insights_act_issue` and `insights_act_class` of *Making the tables by
hand*. The rest are there already. A view's statement would stop with *ERROR 1050: Table ... already exists*.

A row whose `sys_updated_on` differs from ServiceNow's in either direction (a database restored from an older backup)
is read again.

## Making the tables by hand

The first run makes the tables and views itself. If your writer account may not create them
(`servicenow_insights_db_create: false`), make them once as root with these statements, in `site_reports`. Then the
writer needs only SELECT, INSERT, UPDATE and DELETE.

On a database that already has some of them (an upgrade), run only the statements of what is missing. The tables'
statements may run again, the views' may not (*ERROR 1050*).

<!-- the statements: site_insights_db.ddl(), word for word, a block per statement (tests/test_servicenow_insights.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_run (
  run_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  source VARCHAR(190) NOT NULL,
  period VARCHAR(16) NOT NULL,
  window_start DATETIME NOT NULL,
  window_end DATETIME NOT NULL,
  month CHAR(7) NOT NULL,
  partial TINYINT NOT NULL DEFAULT 0,
  data_end DATETIME NULL,
  written_at DATETIME NOT NULL,
  job VARCHAR(64) NOT NULL DEFAULT '',
  portal_meta JSON,
  UNIQUE KEY run_key (source, period, window_end)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_node (
  run_id BIGINT UNSIGNED NOT NULL,
  variant VARCHAR(8) NOT NULL DEFAULT '',
  node VARCHAR(255) NOT NULL,
  label VARCHAR(190) NOT NULL DEFAULT '',
  level VARCHAR(16) NOT NULL DEFAULT '',
  parent VARCHAR(255) NOT NULL DEFAULT '',
  depth INT NOT NULL DEFAULT 0,
  incidents INT NULL,
  requests INT NULL,
  resolved INT NULL,
  backlog INT NULL,
  sla_met_pct DECIMAL(6,2) NULL,
  median_resolve_h DECIMAL(12,2) NULL,
  PRIMARY KEY (run_id, variant, node)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_figure (
  run_id BIGINT UNSIGNED NOT NULL,
  variant VARCHAR(8) NOT NULL DEFAULT '',
  node VARCHAR(255) NOT NULL,
  metric VARCHAR(64) NOT NULL,
  label VARCHAR(190) NOT NULL DEFAULT '',
  value DOUBLE NOT NULL,
  PRIMARY KEY (run_id, variant, node, metric, label),
  KEY by_metric (metric, node)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_ticket (
  source VARCHAR(190) NOT NULL,
  sys_id VARCHAR(64) NOT NULL,
  tbl VARCHAR(40) NOT NULL,
  number VARCHAR(40) NOT NULL DEFAULT '',
  updated_on DATETIME NULL,
  active TINYINT NOT NULL DEFAULT 1,
  opened_at DATETIME NULL,
  done_at DATETIME NULL,
  grp VARCHAR(255) NOT NULL DEFAULT '',
  code VARCHAR(8) NOT NULL,
  fields JSON NOT NULL,
  follow JSON NOT NULL,
  written_at DATETIME NOT NULL,
  portal_run BIGINT UNSIGNED,
  snapshot_open DATETIME,
  snapshot_done DATETIME,
  last_update DATETIME,
  node_id VARCHAR(20),
  ticket_type VARCHAR(12),
  priority TINYINT,
  state_code VARCHAR(40),
  category VARCHAR(190),
  vip TINYINT,
  response TINYINT,
  resolution TINYINT,
  respond_h DOUBLE,
  resolve_h DOUBLE,
  on_hold TINYINT,
  hops INT,
  came_back TINYINT,
  outcome VARCHAR(80),
  KEY by_scope (portal_run, node_id),
  KEY by_filter (portal_run, ticket_type, priority, state_code, category),
  KEY by_sla (portal_run, response, resolution),
  PRIMARY KEY (source, sys_id),
  KEY by_done (source, done_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_act_issue (
  source VARCHAR(190) NOT NULL,
  cache_key VARCHAR(190) NOT NULL,
  issue_no INT NOT NULL,
  label VARCHAR(80) NOT NULL,
  kind VARCHAR(16) NOT NULL DEFAULT 'incident',
  self_service TINYINT NOT NULL DEFAULT 0,
  written_at DATETIME NOT NULL,
  PRIMARY KEY (source, cache_key, issue_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_act_class (
  source VARCHAR(190) NOT NULL,
  cache_key VARCHAR(190) NOT NULL,
  key_hash CHAR(64) NOT NULL,
  issue_no INT NOT NULL,
  written_at DATETIME NOT NULL,
  PRIMARY KEY (source, cache_key, key_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_org (
  run_id BIGINT UNSIGNED NOT NULL,
  node_id VARCHAR(20) NOT NULL,
  label VARCHAR(190),
  parent VARCHAR(20),
  depth INT,
  site VARCHAR(190),
  group_id VARCHAR(64),
  report_node VARCHAR(255),
  PRIMARY KEY (run_id, node_id),
  KEY by_group (run_id, group_id),
  KEY by_parent (run_id, parent)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_detail (
  source VARCHAR(190) NOT NULL,
  run_id BIGINT UNSIGNED NOT NULL,
  part INT NOT NULL,
  payload JSON NOT NULL,
  PRIMARY KEY (source, run_id, part)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS insights_queue (
  source VARCHAR(190) NOT NULL,
  run_id BIGINT UNSIGNED NOT NULL,
  node_id VARCHAR(20),
  ticket_type VARCHAR(12),
  priority TINYINT,
  state_code VARCHAR(40),
  category VARCHAR(190),
  number VARCHAR(40),
  reasons VARCHAR(100),
  sla_name VARCHAR(190),
  pct DOUBLE,
  left_h DOUBLE,
  age_days INT,
  link VARCHAR(1024),
  last_update DATETIME,
  hold_reason VARCHAR(190),
  excerpt VARCHAR(100),
  assignee VARCHAR(190),
  KEY by_queue (source, run_id, node_id, priority),
  KEY by_age (run_id, age_days, left_h),
  KEY by_number (source, number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE VIEW insights_v_month_run AS SELECT *
FROM (SELECT r.run_id, r.source, r.period, r.window_start AS period_start, r.window_end AS period_end, r.month, r.partial,
  ROW_NUMBER() OVER (PARTITION BY r.source, r.period, r.month ORDER BY r.window_end DESC) AS newest
  FROM insights_run r) x
WHERE newest = 1;
```

```sql
CREATE VIEW insights_v_latest_run AS SELECT *
FROM (SELECT r.run_id, r.source, r.period, r.window_start AS period_start, r.window_end AS period_end, r.month, r.partial,
  ROW_NUMBER() OVER (PARTITION BY r.source, r.period ORDER BY r.window_end DESC) AS newest
  FROM insights_run r) x
WHERE newest = 1;
```

```sql
CREATE VIEW insights_v_labelled AS SELECT r.run_id,
  r.source,
  r.period,
  r.window_start AS period_start,
  r.window_end AS period_end,
  r.month,
  r.partial,
  n.node,
  n.variant,
  n.label,
  n.level,
  n.depth,
  n.parent,
  f.metric,
  f.label AS item,
  f.value
FROM insights_run r
JOIN insights_node n ON n.run_id = r.run_id
JOIN insights_figure f ON f.run_id = n.run_id AND f.variant = n.variant AND f.node = n.node AND f.label <> '';
```

```sql
CREATE VIEW insights_v_service AS SELECT r.run_id,
  r.source,
  r.period,
  r.window_start AS period_start,
  r.window_end AS period_end,
  r.month,
  r.partial,
  n.node,
  n.variant,
  n.label,
  n.level,
  n.depth,
  n.parent,
  MAX(CASE WHEN f.metric = 'sla_met_pct' THEN f.value END) AS sla_met_pct,
  MAX(CASE WHEN f.metric = 'response_met_pct' THEN f.value END) AS response_met_pct,
  MAX(CASE WHEN f.metric = 'fcr_pct' THEN f.value END) AS fcr_pct,
  MAX(CASE WHEN f.metric = 'fcr_desk_pct' THEN f.value END) AS fcr_desk_pct,
  MAX(CASE WHEN f.metric = 'reopen_pct' THEN f.value END) AS reopen_pct,
  MAX(CASE WHEN f.metric = 'reopen7_pct' THEN f.value END) AS reopen7_pct,
  MAX(CASE WHEN f.metric = 'median_resolve_h' THEN f.value END) AS median_resolve_h
FROM insights_run r
JOIN insights_node n ON n.run_id = r.run_id
LEFT JOIN insights_figure f ON f.run_id = n.run_id AND f.variant = n.variant AND f.node = n.node AND f.label = ''
GROUP BY r.run_id, r.source, r.period, r.window_start, r.window_end, r.month, r.partial, n.run_id, n.variant, n.node, n.label, n.level, n.depth, n.parent;
```

```sql
CREATE VIEW insights_v_volume AS SELECT r.run_id,
  r.source,
  r.period,
  r.window_start AS period_start,
  r.window_end AS period_end,
  r.month,
  r.partial,
  n.node,
  n.variant,
  n.label,
  n.level,
  n.depth,
  n.parent,
  MAX(CASE WHEN f.metric = 'incidents' THEN f.value END) AS incidents,
  MAX(CASE WHEN f.metric = 'requests' THEN f.value END) AS requests,
  MAX(CASE WHEN f.metric = 'changes' THEN f.value END) AS changes,
  MAX(CASE WHEN f.metric = 'problems' THEN f.value END) AS problems,
  MAX(CASE WHEN f.metric = 'resolved' THEN f.value END) AS resolved,
  MAX(CASE WHEN f.metric = 'backlog' THEN f.value END) AS backlog,
  MAX(CASE WHEN f.metric = 'open_old' THEN f.value END) AS open_old
FROM insights_run r
JOIN insights_node n ON n.run_id = r.run_id
LEFT JOIN insights_figure f ON f.run_id = n.run_id AND f.variant = n.variant AND f.node = n.node AND f.label = ''
GROUP BY r.run_id, r.source, r.period, r.window_start, r.window_end, r.month, r.partial, n.run_id, n.variant, n.node, n.label, n.level, n.depth, n.parent;
```

```sql
CREATE VIEW insights_v_process AS SELECT r.run_id,
  r.source,
  r.period,
  r.window_start AS period_start,
  r.window_end AS period_end,
  r.month,
  r.partial,
  n.node,
  n.variant,
  n.label,
  n.level,
  n.depth,
  n.parent,
  MAX(CASE WHEN f.metric = 'hops_over_pct' THEN f.value END) AS hops_over_pct,
  MAX(CASE WHEN f.metric = 'hops_open' THEN f.value END) AS hops_open,
  MAX(CASE WHEN f.metric = 'hold_open' THEN f.value END) AS hold_open,
  MAX(CASE WHEN f.metric = 'hold_no_reason' THEN f.value END) AS hold_no_reason,
  MAX(CASE WHEN f.metric = 'at_risk' THEN f.value END) AS at_risk,
  MAX(CASE WHEN f.metric = 'breached' THEN f.value END) AS breached,
  MAX(CASE WHEN f.metric = 'handoff_pct' THEN f.value END) AS handoff_pct,
  MAX(CASE WHEN f.metric = 'pingpong_pct' THEN f.value END) AS pingpong_pct,
  MAX(CASE WHEN f.metric = 'matrix_off_pct' THEN f.value END) AS matrix_off_pct,
  MAX(CASE WHEN f.metric = 'closure_late' THEN f.value END) AS closure_late,
  MAX(CASE WHEN f.metric = 'changes_failed' THEN f.value END) AS changes_failed,
  MAX(CASE WHEN f.metric = 'changes_backed_out' THEN f.value END) AS changes_backed_out,
  MAX(CASE WHEN f.metric = 'ctasks_overdue' THEN f.value END) AS ctasks_overdue
FROM insights_run r
JOIN insights_node n ON n.run_id = r.run_id
LEFT JOIN insights_figure f ON f.run_id = n.run_id AND f.variant = n.variant AND f.node = n.node AND f.label = ''
GROUP BY r.run_id, r.source, r.period, r.window_start, r.window_end, r.month, r.partial, n.run_id, n.variant, n.node, n.label, n.level, n.depth, n.parent;
```

```sql
CREATE VIEW insights_v_lifecycle AS SELECT r.run_id,
  r.source,
  r.period,
  r.window_start AS period_start,
  r.window_end AS period_end,
  r.month,
  r.partial,
  n.node,
  n.variant,
  n.label,
  n.level,
  n.depth,
  n.parent,
  MAX(CASE WHEN f.metric = 'state_new_h' THEN f.value END) AS state_new_h,
  MAX(CASE WHEN f.metric = 'state_progress_h' THEN f.value END) AS state_progress_h,
  MAX(CASE WHEN f.metric = 'state_hold_h' THEN f.value END) AS state_hold_h,
  MAX(CASE WHEN f.metric = 'state_resolved_h' THEN f.value END) AS state_resolved_h,
  MAX(CASE WHEN f.metric = 'hold_share_pct' THEN f.value END) AS hold_share_pct
FROM insights_run r
JOIN insights_node n ON n.run_id = r.run_id
LEFT JOIN insights_figure f ON f.run_id = n.run_id AND f.variant = n.variant AND f.node = n.node AND f.label = ''
GROUP BY r.run_id, r.source, r.period, r.window_start, r.window_end, r.month, r.partial, n.run_id, n.variant, n.node, n.label, n.level, n.depth, n.parent;
```

```sql
CREATE VIEW insights_v_quality AS SELECT r.run_id,
  r.source,
  r.period,
  r.window_start AS period_start,
  r.window_end AS period_end,
  r.month,
  r.partial,
  n.node,
  n.variant,
  n.label,
  n.level,
  n.depth,
  n.parent,
  MAX(CASE WHEN f.metric = 'notes_good_pct' THEN f.value END) AS notes_good_pct,
  MAX(CASE WHEN f.metric = 'notes_thin_pct' THEN f.value END) AS notes_thin_pct,
  MAX(CASE WHEN f.metric = 'notes_bare_pct' THEN f.value END) AS notes_bare_pct,
  MAX(CASE WHEN f.metric = 'filed_other_pct' THEN f.value END) AS filed_other_pct,
  MAX(CASE WHEN f.metric = 'filed_no_ci_pct' THEN f.value END) AS filed_no_ci_pct,
  MAX(CASE WHEN f.metric = 'filed_short_pct' THEN f.value END) AS filed_short_pct,
  MAX(CASE WHEN f.metric = 'after_hours_pct' THEN f.value END) AS after_hours_pct,
  MAX(CASE WHEN f.metric = 'survey_avg' THEN f.value END) AS survey_avg,
  MAX(CASE WHEN f.metric = 'survey_n' THEN f.value END) AS survey_n
FROM insights_run r
JOIN insights_node n ON n.run_id = r.run_id
LEFT JOIN insights_figure f ON f.run_id = n.run_id AND f.variant = n.variant AND f.node = n.node AND f.label = ''
GROUP BY r.run_id, r.source, r.period, r.window_start, r.window_end, r.month, r.partial, n.run_id, n.variant, n.node, n.label, n.level, n.depth, n.parent;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('servicenow_insights', 1, UTC_TIMESTAMP());
```
<!-- end of the statements -->

## The capacity trends' points (1.52.0)

*NetApp ONTAP - capacity trends* ([NETAPP.md](NETAPP.md#capacity-trends)) can keep its points here too. AAP keeps a
job for 120 days by default; the database keeps a point for `ontap_capacity_db_keep_days` (800).

1. Add the **Report database** credential (the writer's) to the template *NetApp ONTAP - capacity trends*.
2. Launch it. The first run makes the table `ontap_capacity_point` and writes its point.
3. Open the report, section *How this was made*. It says `The report database (...) holds 1 run`.

| | |
|---|---|
| What a run writes | a row per cluster, aggregate and volume: when it was read, the job, names, size and used bytes; for a volume its snapshot reserve and the snapshots' bytes |
| How much | a row is about 200 bytes. 500 volumes read daily for 800 days: about 400,000 rows |
| What a run deletes | the rows older than `ontap_capacity_db_keep_days` |
| When the database is down | one warning in the job output. The report goes on with AAP's job history. The job stays green |
| A dry run (Check) | reads, writes nothing |
| Turning it off | `ontap_capacity_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE ontap_capacity_point;` and `DELETE FROM schema_version WHERE component = 'ontap_capacity';` |

The key is the cluster, the kind (`cluster`, `aggregate`, `volume`), the object's UUID and the time it was read. A job
launched again for the same time writes the same rows again, not new ones.

**By hand.** If the writer may not create tables, set `ontap_capacity_db_create: false` and make the table once as
root, in `site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE. The first statement is the one of
*Making the tables by hand*; it may run again.

<!-- the statements: site_ontap_capacity_db.ddl(), word for word (tests/test_ontap_capacity.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_capacity_point (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  cluster VARCHAR(64) NOT NULL,
  cluster_name VARCHAR(255) NOT NULL DEFAULT '',
  kind VARCHAR(16) NOT NULL,
  uuid VARCHAR(64) NOT NULL,
  name VARCHAR(255) NOT NULL DEFAULT '',
  svm VARCHAR(255) NOT NULL DEFAULT '',
  size_b BIGINT UNSIGNED NOT NULL,
  used_b BIGINT UNSIGNED NOT NULL,
  reserve_pct DECIMAL(6,2) NULL,
  snap_used_b BIGINT UNSIGNED NULL,
  PRIMARY KEY (cluster, kind, uuid, read_at),
  KEY ontap_capacity_point_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('ontap_capacity', 1, UTC_TIMESTAMP());
```
<!-- end of the capacity statements -->

| Setting | Default | What it does |
|---|---|---|
| `ontap_capacity_db` | `true` | Keep the points here when the template has the credential |
| `ontap_capacity_db_create` | `true` | Make the table on the first run |
| `ontap_capacity_db_timeout` | `10` | Seconds to connect |
| `ontap_capacity_db_keep_days` | `800` | Delete older points. `0`: never |

## The STIG scorecard's points (1.58.0)

The STIG compliance scorecard ([CKL_IMPORT.md](CKL_IMPORT.md#the-stig-compliance-scorecard-1580)) can keep its points
here too. AAP keeps a job for 120 days by default; the database keeps a point for `stigman_scorecard_db_keep_days` (800).

1. Add the **Report database** credential (the writer's) to the template *STIG Manager - import checklists*.
2. Launch it with the survey choice `scorecard`. The first run makes the tables `stig_scorecard_point`,
   `stig_scorecard_platform` (1.67.0) and `stig_scorecard_host` (1.68.0), and writes its point.
3. Read the end of the job output, or *How the scorecard counts* in the report. The first run says
   `Earlier points: 0 from AAP's job history, 0 from the report database.` The next day's run counts 1.

| | |
|---|---|
| What a run writes | a row per collection: when it was read, the job, the collection's id and name, its assets, CAT I, CAT II and CAT III open, and its open rules with their hosts (JSON). 1.67.0: a row per collection and platform too, with its rules. 1.68.0: a row per host and platform, its CAT I, II and III open. 1.70.0: the CORA counts (CAT I, II, III) in the same JSON, of the collection and of each platform |
| How much | a row is a few kilobytes: about 100 bytes per open rule and host. 4 collections read daily for 800 days: 3,200 rows. The host table: a short row per host and platform, 400 hosts read daily for 800 days about 320,000 rows (about 40 MB) |
| What a run deletes | the rows older than `stigman_scorecard_db_keep_days` |
| When the database is down | one warning in the job output. The scorecard goes on with AAP's job history. The job stays green |
| A dry run (Check) | reads, writes nothing |
| Turning it off | `stigman_scorecard_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE stig_scorecard_host;`, `DROP TABLE stig_scorecard_platform;`, `DROP TABLE stig_scorecard_point;` and `DELETE FROM schema_version WHERE component = 'stig_scorecard';` |

The key is the collection's id and the time it was read. A job launched again for the same time writes the same rows
again, not new ones. The table holds host names and rule ids, as STIG Manager has them. It holds no review text.

**By hand.** If the writer may not create tables, set `stigman_scorecard_db_create: false` and make the table once as
root, in `site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE. The first statement is the one of
*Making the tables by hand*; it may run again.

<!-- the statements: site_stig_scorecard_db.ddl(), word for word (tests/test_stig_scorecard.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS stig_scorecard_point (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  collection VARCHAR(64) NOT NULL,
  collection_name VARCHAR(255) NOT NULL DEFAULT '',
  assets INT NOT NULL DEFAULT 0,
  cat1 INT NOT NULL DEFAULT 0,
  cat2 INT NOT NULL DEFAULT 0,
  cat3 INT NOT NULL DEFAULT 0,
  rules MEDIUMTEXT NOT NULL,
  PRIMARY KEY (collection, read_at),
  KEY stig_scorecard_point_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS stig_scorecard_platform (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  collection VARCHAR(64) NOT NULL,
  platform VARCHAR(64) NOT NULL,
  assets INT NOT NULL DEFAULT 0,
  cat1 INT NOT NULL DEFAULT 0,
  cat2 INT NOT NULL DEFAULT 0,
  cat3 INT NOT NULL DEFAULT 0,
  rules MEDIUMTEXT NOT NULL,
  PRIMARY KEY (collection, platform, read_at),
  KEY stig_scorecard_platform_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS stig_scorecard_host (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  collection VARCHAR(64) NOT NULL,
  asset VARCHAR(255) NOT NULL,
  platform VARCHAR(64) NOT NULL,
  cat1 INT NOT NULL DEFAULT 0,
  cat2 INT NOT NULL DEFAULT 0,
  cat3 INT NOT NULL DEFAULT 0,
  PRIMARY KEY (collection, asset, platform, read_at),
  KEY stig_scorecard_host_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('stig_scorecard', 3, UTC_TIMESTAMP());
```
<!-- end of the scorecard statements -->

**From an older release (schema version 1 or 2).** The first run of 1.68.0 makes the tables it lacks and sets the
version to 3:

- `stig_scorecard_platform` (1.67.0): each collection's platforms.
- `stig_scorecard_host` (1.68.0): each host's CAT I, II and III open, per platform.

The rows kept before stay as they are. Their runs have no hosts: their week compares rule by rule. The job output says
`made the tables of schema version 3`. With `stigman_scorecard_db_create: false`, run these three statements once as
root:

<!-- the upgrade: site_stig_scorecard_db.ddl_upgrade(), word for word -->
```sql
CREATE TABLE IF NOT EXISTS stig_scorecard_platform (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  collection VARCHAR(64) NOT NULL,
  platform VARCHAR(64) NOT NULL,
  assets INT NOT NULL DEFAULT 0,
  cat1 INT NOT NULL DEFAULT 0,
  cat2 INT NOT NULL DEFAULT 0,
  cat3 INT NOT NULL DEFAULT 0,
  rules MEDIUMTEXT NOT NULL,
  PRIMARY KEY (collection, platform, read_at),
  KEY stig_scorecard_platform_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS stig_scorecard_host (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  collection VARCHAR(64) NOT NULL,
  asset VARCHAR(255) NOT NULL,
  platform VARCHAR(64) NOT NULL,
  cat1 INT NOT NULL DEFAULT 0,
  cat2 INT NOT NULL DEFAULT 0,
  cat3 INT NOT NULL DEFAULT 0,
  PRIMARY KEY (collection, asset, platform, read_at),
  KEY stig_scorecard_host_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
UPDATE schema_version SET version = 3, applied_at = UTC_TIMESTAMP() WHERE component = 'stig_scorecard';
```

Until then the scorecard keeps and reads what the tables there hold, and says what is not kept.

| Setting | Default | What it does |
|---|---|---|
| `stigman_scorecard_db` | `true` | Keep the points here when the template has the credential |
| `stigman_scorecard_db_create` | `true` | Make the table on the first run |
| `stigman_scorecard_db_keep_days` | `800` | Delete older points. `0`: never |

## The replication trend's points (1.63.0)

The *Active Directory health report* ([ACTIVE_DIRECTORY.md](ACTIVE_DIRECTORY.md)) draws each AD site's worst
replication age over 14 days. AAP's job history is enough for that. The database is optional: it keeps the points
when AAP's history is short (an hourly run, a cleaned job list).

1. Add the **Report database** credential (the writer's) to the template *Active Directory health report*.
2. Launch it. The first run makes the table `ad_repl_point` and writes its points.
3. The job output shows `ad_repl_point` made, and the next run's trend counts the point.

| | |
|---|---|
| What a run writes | a row per AD site: when it was read, the job, the site's name, its worst replication age in hours and its status |
| How much | a row is under 100 bytes. 5 sites read daily for 400 days: 2,000 rows |
| What a run deletes | the rows older than `ad_repl_db_keep_days` |
| When the database is down | one warning in the job output. The trend goes on with AAP's job history. The job stays green |
| A dry run (Check) | reads, writes nothing |
| Turning it off | `ad_repl_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE ad_repl_point;` and `DELETE FROM schema_version WHERE component = 'ad_repl';` |

The key is the site and the time it was read. The table holds site names only: no DC, account or error text.

**By hand.** If the writer may not create tables, set `ad_repl_db_create: false` and make the table once as root, in
`site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE. The first statement is the one of *Making the
tables by hand*; it may run again.

<!-- the statements: site_ad_repl_db.ddl(), word for word (tests/test_ad_repl.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ad_repl_point (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  site VARCHAR(255) NOT NULL,
  worst_hours DECIMAL(10,2) NULL,
  status VARCHAR(16) NOT NULL DEFAULT '',
  PRIMARY KEY (site, read_at),
  KEY ad_repl_point_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('ad_repl', 1, UTC_TIMESTAMP());
```
<!-- end of the replication statements -->

| Setting | Default | What it does |
|---|---|---|
| `ad_repl_db` | `true` | Keep the points here when the template has the credential |
| `ad_repl_db_create` | `true` | Make the table on the first run |
| `ad_repl_db_timeout` | `10` | Seconds to connect |
| `ad_repl_db_keep_days` | `400` | Delete older points. `0`: never |

## The AD runs for the portal (1.101.2)

The site portal's live *Active Directory* page (`/portal/ad`, [SITE_PORTAL.md](SITE_PORTAL.md)) reads the AD job's runs
from here: each DC now, since when, its last runs, the replication links that need a look, the last 7 days.

1. Add the **Report database** credential (the writer's) to the template *Active Directory health report*. The template
   setup job attaches it when `aap_templates_credentials` maps `report_db`.
2. Add the **Report database** credential with the read-only account `report_reader` to the template *Site portal -
   deploy*. The template setup job attaches it when `aap_templates_credentials` maps `report_db_reader`.
3. Launch the AD job: the first run makes the tables and writes its run. Run *Site portal - deploy* once.

| | |
|---|---|
| What a run writes | one row in `ad_run` (when, the job, its template, the status and counts, the DCs to find in SolarWinds, why its rows could not be made when so, how many DCs the replication read knew and read in full), a row per DC in `ad_dc` (its host-label `dc`, AD domain, `dns_host`, `dsa_guid`, site name, matched `node_id`, `stale_dsa`, whether it and its replication were read, status, problems, the worst one's text) and a row per replication link in `ad_link` (its AD domain, host-label `src`, `dst`, readable `frm` and `to_dc`, exact `nc_dn` partition, last success, failures, error, status; `link_key` hashes the receiving host label, source host label (or `dsa:<guid>`) and lower-case partition DN) |
| Schema version | 4 (`schema_version` component `ad_run`). Versions 1, 2 and 3 were only in builds before 1.101.2 shipped: drop the three tables and its row, the next run makes them again |
| How much | 10 DCs and 40 links every 30 minutes: about 2,400 rows a day, size depends on the stored names and DNs |
| What a run deletes | its own template's runs older than `ad_db_keep_days`, with their rows (another forest's job keeps its own) |
| When the database is down | one warning in the job output. The report goes on, the job stays green. The portal's page shows the run before |
| A dry run (Check) | logs in and looks at the tables, writes nothing |
| Who reads it | the portal and the VM outage review, as `report_reader` (SELECT only). A writer's login works too: the portal's deploy says so in a warning |
| Turning it off | `ad_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE ad_link, ad_dc, ad_run;` and `DELETE FROM schema_version WHERE component = 'ad_run';` |

The rows hold DC, site and partition names, the replication error codes and the AD problems' text: no account, password
or event detail.

**By hand.** If the writer may not create tables, set `ad_db_create: false` and make them once as root, in `site_reports`.
The writer then needs SELECT, INSERT, UPDATE and DELETE.

A run supports one forest and one AD domain. A DC's key is its lower-case host label, even after a site move or an
NTDS object replacement. The domain comes from AD, never the host's DNS suffix: `dc01.example.mil` can belong to
`ad.example.mil`. A second domain or forest in AD data refuses the run with status `unknown`; no DCs or links are kept.
Unpolled DCs remain visible as `not polled`. Without discovery the coverage is unknown. An unresolved source is
`dsa:<guid>` (shown as `unknown DSA`) and does not count as a DC. A second NTDS object for one name is flagged
`stale DSA, metadata cleanup`. The portal reads SolarWinds by the `node_id` saved with the run.

<!-- the statements: site_ad_db.ddl(), word for word (tests/test_portal_ad.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ad_run (
  run_id BIGINT NOT NULL AUTO_INCREMENT,
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  template_id BIGINT NOT NULL DEFAULT 0,
  status VARCHAR(16) NOT NULL DEFAULT '',
  critical INT NOT NULL DEFAULT 0,
  warning INT NOT NULL DEFAULT 0,
  dcs INT NOT NULL DEFAULT 0,
  dcs_read INT NOT NULL DEFAULT 0,
  live MEDIUMTEXT NULL,
  why VARCHAR(300) NOT NULL DEFAULT '',
  repl_dcs INT NOT NULL DEFAULT 0,
  repl_read INT NOT NULL DEFAULT 0,
  PRIMARY KEY (run_id),
  KEY ad_run_read_at (read_at),
  KEY ad_run_template (template_id, read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ad_dc (
  run_id BIGINT NOT NULL,
  dc VARCHAR(191) NOT NULL,
  domain VARCHAR(191) NOT NULL DEFAULT '',
  dns_host VARCHAR(255) NOT NULL DEFAULT '',
  dsa_guid VARCHAR(36) NOT NULL DEFAULT '',
  node_id BIGINT NULL,
  stale_dsa TINYINT NOT NULL DEFAULT 0,
  site VARCHAR(191) NOT NULL DEFAULT '',
  is_read TINYINT NOT NULL DEFAULT 0,
  repl_read TINYINT NOT NULL DEFAULT 0,
  status VARCHAR(16) NOT NULL DEFAULT '',
  problems INT NOT NULL DEFAULT 0,
  worst VARCHAR(300) NOT NULL DEFAULT '',
  PRIMARY KEY (run_id, dc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ad_link (
  run_id BIGINT NOT NULL,
  link_key CHAR(40) NOT NULL,
  domain VARCHAR(191) NOT NULL DEFAULT '',
  dst VARCHAR(191) NOT NULL,
  nc_dn TEXT NOT NULL,
  frm VARCHAR(191) NOT NULL,
  src VARCHAR(255) NOT NULL DEFAULT '',
  to_dc VARCHAR(191) NOT NULL,
  nc VARCHAR(191) NOT NULL DEFAULT '',
  last_success DATETIME NULL,
  failures INT NOT NULL DEFAULT 0,
  error VARCHAR(255) NOT NULL DEFAULT '',
  last_failure DATETIME NULL,
  status VARCHAR(16) NOT NULL DEFAULT '',
  PRIMARY KEY (run_id, link_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('ad_run', 4, UTC_TIMESTAMP());
```
<!-- end of the AD runs statements -->

| Setting | Default | What it does |
|---|---|---|
| `ad_db` | `true` | Keep each run here when the template has the credential |
| `ad_db_create` | `true` | Make the tables on the first run |
| `ad_db_keep_days` | `400` | Delete this template's older runs. `0`: never |

## The NetApp page's runs (portal)

The site portal's **NetApp** page (`/portal/netapp`, [SITE_PORTAL.md](SITE_PORTAL.md), [NETAPP.md](NETAPP.md) *The live page*)
reads *NetApp - refresh volume list*'s runs from here: each LUN and volume, how full and how fast it fills, the
aggregates, and the health parts.

1. Add the **Report database** credential (the writer's) to *NetApp - refresh volume list*. The template setup job
   attaches it when `aap_templates_credentials` maps `report_db`.
2. *Site portal - deploy* needs the read-only `report_reader` login (the same as the AD page): `GRANT SELECT` on `site_reports.*`.
3. The next run of the refresh makes the tables and writes its run. The portal shows the **NetApp** tab once there is one.

| | |
|---|---|
| What a run writes | one row in `ontap_live_run` (when, the job, its template, the clusters and what could not be read, the expand template and its question, the page's settings), a row per LUN and per volume in `ontap_live_volume` (sizes, how full and from which source - `datastore`, `LUN` or `volume` - thick or thin, the datastore, whether the expand job offers it and its survey choice, or why not; the growth, the days until full and the status, worked out by the writer), a row per aggregate in `ontap_live_aggr` (with the days until `ontap_expand_aggr_max_pct`, kept but not shown on the page; its status from its used % only), a point per LUN, volume and aggregate in `ontap_live_point` (a history of its own per measurement source and UUID: vCenter lost or a LUN made again starts a new one), a row per snapshot in `ontap_live_snapshot` (identity, creation, size, owners and protection), and one JSON document per part in `ontap_live_part` (`snapshots`, `snapmirror`, `nodes`, `disks`, `ems`, `clusters`, `perf`) |
| Schema version | 1 (`schema_version` component `ontap_live`) |
| How much | 500 LUNs and volumes every 15 minutes: about 48,000 points a day; full runs are kept for 48 hours, SnapMirror parts and growth points for 14 days by default |
| When the database is down | one warning in the job output; the survey is written as before, the job stays green. The portal shows the run before |
| A dry run (Check) | logs in and looks at the tables, writes nothing |
| Who reads it | the portal, as `report_reader` (SELECT only) |
| Turning it off | `ontap_live_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE ontap_live_snapshot, ontap_live_part, ontap_live_point, ontap_live_aggr, ontap_live_volume, ontap_live_run;` and `DELETE FROM schema_version WHERE component = 'ontap_live';` |

**By hand.** If the writer may not create tables, set `ontap_live_db_create: false` and make them once as root, in
`site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE.

**A table from a test build.** Each run checks every column of its tables. A column a pre-release build did not have is
added (`ALTER TABLE`, the writer needs ALTER); with `ontap_live_db_create: false` the run says which one, and an admin
adds it, e.g.:

```sql
ALTER TABLE ontap_live_volume ADD COLUMN pt_obj CHAR(40) NOT NULL DEFAULT '';
ALTER TABLE ontap_live_snapshot ADD COLUMN size_source VARCHAR(4) NOT NULL DEFAULT 'rest';
```

### SA-ONTAPDB-01

With `ontap_live_db_create: false` on a pre-1.157.0 database whose `used_b` / `full_used_b` columns are still `NOT NULL`, run: `ALTER TABLE ontap_live_volume MODIFY COLUMN used_b BIGINT NULL; ALTER TABLE ontap_live_volume MODIFY COLUMN full_used_b BIGINT NULL; ALTER TABLE ontap_live_aggr MODIFY COLUMN used_b BIGINT NULL;`

Or drop the NetApp live tables and the `schema_version` row (*Removing it* above): the next run makes them again.

<!-- the statements: site_ontap_live_db.ddl(), word for word (tests/test_netapp_live.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_live_run (
  run_id BIGINT NOT NULL AUTO_INCREMENT,
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  template_id BIGINT NOT NULL DEFAULT 0,
  clusters TEXT NULL,
  not_read TEXT NULL,
  expand_template VARCHAR(255) NOT NULL DEFAULT '',
  expand_question VARCHAR(128) NOT NULL DEFAULT '',
  opts TEXT NULL,
  volumes INT NOT NULL DEFAULT 0,
  offered INT NOT NULL DEFAULT 0,
  PRIMARY KEY (run_id),
  KEY ontap_live_run_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_live_volume (
  run_id BIGINT NOT NULL,
  row_key CHAR(40) NOT NULL,
  address VARCHAR(191) NOT NULL,
  cluster VARCHAR(191) NOT NULL DEFAULT '',
  svm VARCHAR(191) NOT NULL DEFAULT '',
  volume VARCHAR(191) NOT NULL,
  lun VARCHAR(255) NOT NULL DEFAULT '',
  luns INT NOT NULL DEFAULT 0,
  size_b BIGINT NOT NULL DEFAULT 0,
  used_b BIGINT NULL,
  aggr VARCHAR(191) NOT NULL DEFAULT '',
  aggr_free_b BIGINT NOT NULL DEFAULT 0,
  datastore VARCHAR(255) NOT NULL DEFAULT '',
  ds_kind VARCHAR(8) NOT NULL DEFAULT '',
  offered TINYINT NOT NULL DEFAULT 0,
  why VARCHAR(300) NOT NULL DEFAULT '',
  choice TEXT NULL,
  root TINYINT NOT NULL DEFAULT 0,
  full_size_b BIGINT NOT NULL DEFAULT 0,
  full_used_b BIGINT NULL,
  full_src VARCHAR(16) NOT NULL DEFAULT '',
  thick TINYINT NOT NULL DEFAULT 0,
  pt_obj CHAR(40) NOT NULL DEFAULT '',
  growth_gb_day DOUBLE NULL,
  days_full DOUBLE NULL,
  rate_why VARCHAR(120) NOT NULL DEFAULT '',
  status VARCHAR(16) NOT NULL DEFAULT '',
  PRIMARY KEY (run_id, row_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_live_aggr (
  run_id BIGINT NOT NULL,
  address VARCHAR(191) NOT NULL,
  aggr VARCHAR(191) NOT NULL,
  cluster VARCHAR(191) NOT NULL DEFAULT '',
  node VARCHAR(191) NOT NULL DEFAULT '',
  size_b BIGINT NOT NULL DEFAULT 0,
  used_b BIGINT NULL,
  growth_gb_day DOUBLE NULL,
  days_limit DOUBLE NULL,
  days_full DOUBLE NULL,
  rate_why VARCHAR(120) NOT NULL DEFAULT '',
  status VARCHAR(16) NOT NULL DEFAULT '',
  PRIMARY KEY (run_id, address, aggr)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_live_point (
  address VARCHAR(191) NOT NULL,
  kind VARCHAR(8) NOT NULL,
  obj VARCHAR(255) NOT NULL,
  at_s BIGINT NOT NULL,
  read_at DATETIME NOT NULL,
  size_b BIGINT NOT NULL DEFAULT 0,
  used_b BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (address, kind, obj, at_s),
  KEY ontap_live_point_at (at_s)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_live_part (
  run_id BIGINT NOT NULL,
  part VARCHAR(16) NOT NULL,
  body MEDIUMTEXT NOT NULL,
  PRIMARY KEY (run_id, part)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS ontap_live_snapshot (
  run_id BIGINT NOT NULL,
  cluster VARCHAR(255) NOT NULL,
  svm VARCHAR(255) NOT NULL,
  volume VARCHAR(255) NOT NULL,
  volume_uuid CHAR(36) NOT NULL,
  name VARCHAR(255) NOT NULL,
  uuid CHAR(36) NOT NULL,
  created DATETIME(6) NULL,
  size_bytes BIGINT UNSIGNED NULL,
  owners JSON NOT NULL,
  label VARCHAR(255) NOT NULL,
  protected_reason TEXT NOT NULL,
  size_source VARCHAR(4) NOT NULL DEFAULT 'rest',
  PRIMARY KEY (run_id, cluster, volume_uuid, uuid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('ontap_live', 1, UTC_TIMESTAMP());
```
<!-- end of the NetApp page's statements -->

| Setting | Default | What it does |
|---|---|---|
| `ontap_live_db` | `true` | Keep each run here when the template has the credential |
| `ontap_live_db_create` | `true` | Make the tables on the first run |
| `ontap_live_db_keep_days` / `_keep_hours` | `14` / `48` | Keep growth points for this many days and full runs for this many hours (the newest run is always kept) |
| `ontap_live_db_snapmirror_days` | `14` | Keep the run header, SnapMirror part and its small `sm_summary` part for this many days. The day strip reads the summary and the time selector reads run IDs and timestamps. Only opening a saved run loads its relationship list. After the full-run window, delete volumes, aggregates and other parts. A run without SnapMirror expires with the full-run window. Set to `0` to disable extended retention. |

## The heat grid's points (1.65.0)

The *VM - health report* ([VMWARE.md](VMWARE.md)) draws each cluster's CPU and memory over 30 days and says what
changed since last week. AAP's job history is enough for a daily run. The database is optional: it keeps the points
when AAP's history is short (more than one run a day, a cleaned job list).

1. Add the **Report database** credential (the writer's) to the template *VM - health report*.
2. Launch it. The first run makes the table `vm_heat_point` and writes its points.
3. The job output shows the table made, and the next run's lines count the point.

| | |
|---|---|
| What a run writes | a row per cluster (its CPU and memory used, in percent) and one row of the hosts not OK (`cluster` `*`, JSON) |
| How much | a cluster's row is under 100 bytes. 20 clusters read daily for 400 days: 8,400 rows |
| What a run deletes | the rows older than `vm_heat_db_keep_days` |
| When the database is down | one warning in the job output. The grid goes on with AAP's job history. The job stays green |
| A dry run (Check) | reads, writes nothing |
| Turning it off | `vm_heat_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE vm_heat_point;` and `DELETE FROM schema_version WHERE component = 'vm_heat';` |

The key is the cluster and the time it was read. The table holds cluster and host names and percentages only.

**By hand.** If the writer may not create tables, set `vm_heat_db_create: false` and make the table once as root, in
`site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE. The first statement is the one of *Making the
tables by hand*; it may run again.

<!-- the statements: site_vm_heat_db.ddl(), word for word (tests/test_vmware_heat.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS vm_heat_point (
  read_at DATETIME NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  cluster VARCHAR(255) NOT NULL,
  cpu_pct DECIMAL(5,1) NULL,
  mem_pct DECIMAL(5,1) NULL,
  hosts MEDIUMTEXT NULL,
  PRIMARY KEY (cluster, read_at),
  KEY vm_heat_point_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('vm_heat', 1, UTC_TIMESTAMP());
```
<!-- end of the heat grid statements -->

| Setting | Default | What it does |
|---|---|---|
| `vm_heat_db` | `true` | Keep the points here when the template has the credential |
| `vm_heat_db_create` | `true` | Make the table on the first run |
| `vm_heat_db_timeout` | `10` | Seconds to connect |
| `vm_heat_db_keep_days` | `400` | Delete older points. `0`: never |

## VM performance history

[VM - collect performance](VMWARE.md#vm-performance-history) records CPU and memory for powered-on VMs twice a day.
A monthly percentile needs the underlying samples. Combining daily percentiles would give the wrong answer.
The key uses both instance UUIDs, UTC date and step in seconds. A UTC day always has 288 five-minute slots,
including when Berlin changes clocks. The first observed configuration for that day and step stays with the row.
If the host speed was missing, a later read can fill it in. Historical backfill uses the configuration visible
at collection time. No operator or guest account is stored.

Each counter has a zlib blob of little-endian unsigned 32-bit integers. Divide seconds since UTC midnight by
the step and round down for the slot. `0xFFFFFFFF` marks a missing value. A counter with no values has a NULL
blob and zero count. Each run reads the last 24 hours again and fills empty slots only. A MySQL named lock
allows one collector per database. Each VM batch commits together.
The suffixes `_p50`, `_p95`, `_p99`, `_max` and `_n` give nearest-rank percentiles, maximum and count
of valid samples. `cpu_run_85` counts consecutive points at or above 85% in the longest run that day.
A missing point breaks the run. `last_sample` is the latest slot in Unix seconds.

| Columns | vCenter counters in native units |
|---|---|
| `cpu`, `mhz`, `ready` | cpu.usage (hundredths of a percent, including above 100%), cpu.usagemhz, cpu.ready (ms) |
| `mem`, `consumed`, `balloon` | mem.usage (hundredths of a percent), mem.consumed and mem.vmmemctl (KB) |
| `swap_in`, `swap_out` | mem.swapinRate and mem.swapoutRate (KB/s) |
| `demand`, `costop`, `active`, `swapped`, `maxlimited` | Where kept, cpu.demand, cpu.costop, mem.active, mem.swapped and cpu.maxlimited |

**Size.** About 5 KB per VM-day before packing is a rough estimate for eight 16-bit values per point.
The required 32-bit layout uses exactly 9,216 bytes before compression (288 × 8 × 4).
The 3,000-VM test (`python3 tests/test_vm_metrics.py --bench`, five varying counters, three idle)
measured **3,887.8 bytes** per VM-day with zlib-ng (core 2.22) and **3,992.3 bytes** with zlib 1.3.2
(core 2.16) for the eight compressed blobs alone. Allow extra space for configuration,
summaries, indexes, optional counters and initial coarser history. Database statistics for table size can lag.
Only vCenters with readable five-minute samples are pruned. After 100 days the job clears blobs in batches of 500,
retaining summaries. After 400 days it deletes whole rows
in batches of 500. Zero disables the corresponding action. Deleting a row always deletes any remaining points.

**Making the table by hand.** Normally the job creates the table and registers component `vm_metrics` version 1.
For a restricted writer, run these statements once as the database administrator in `site_reports` and set
`vm_metrics_db_create: false`. Use the host part of the existing writer account.

```sql
CREATE TABLE IF NOT EXISTS schema_version (component VARCHAR(64) NOT NULL PRIMARY KEY, version INT NOT NULL, applied_at DATETIME NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS vm_metric_day (
  vc_uuid CHAR(36) NOT NULL, vm_uuid CHAR(36) NOT NULL, utc_day DATE NOT NULL, step_seconds SMALLINT UNSIGNED NOT NULL,
  name VARCHAR(255) NOT NULL, cpus INT, memory_mb INT, cores_per_socket INT, host_mhz INT,
  cpu_limit_mhz BIGINT, mem_limit_mb BIGINT, cpu_reservation_mhz BIGINT, mem_reservation_mb BIGINT, boot_time DATETIME,
  last_sample BIGINT NOT NULL, cpu_run_85 SMALLINT UNSIGNED NOT NULL, has_points TINYINT NOT NULL DEFAULT 1,
  cpu BLOB, cpu_p50 INT UNSIGNED, cpu_p95 INT UNSIGNED, cpu_p99 INT UNSIGNED, cpu_max INT UNSIGNED, cpu_n INT UNSIGNED,
  mhz BLOB, mhz_p50 INT UNSIGNED, mhz_p95 INT UNSIGNED, mhz_p99 INT UNSIGNED, mhz_max INT UNSIGNED, mhz_n INT UNSIGNED,
  ready BLOB, ready_p50 INT UNSIGNED, ready_p95 INT UNSIGNED, ready_p99 INT UNSIGNED, ready_max INT UNSIGNED, ready_n INT UNSIGNED,
  mem BLOB, mem_p50 INT UNSIGNED, mem_p95 INT UNSIGNED, mem_p99 INT UNSIGNED, mem_max INT UNSIGNED, mem_n INT UNSIGNED,
  consumed BLOB, consumed_p50 INT UNSIGNED, consumed_p95 INT UNSIGNED, consumed_p99 INT UNSIGNED, consumed_max INT UNSIGNED, consumed_n INT UNSIGNED,
  balloon BLOB, balloon_p50 INT UNSIGNED, balloon_p95 INT UNSIGNED, balloon_p99 INT UNSIGNED, balloon_max INT UNSIGNED, balloon_n INT UNSIGNED,
  swap_in BLOB, swap_in_p50 INT UNSIGNED, swap_in_p95 INT UNSIGNED, swap_in_p99 INT UNSIGNED, swap_in_max INT UNSIGNED, swap_in_n INT UNSIGNED,
  swap_out BLOB, swap_out_p50 INT UNSIGNED, swap_out_p95 INT UNSIGNED, swap_out_p99 INT UNSIGNED, swap_out_max INT UNSIGNED, swap_out_n INT UNSIGNED,
  demand BLOB, demand_p50 INT UNSIGNED, demand_p95 INT UNSIGNED, demand_p99 INT UNSIGNED, demand_max INT UNSIGNED, demand_n INT UNSIGNED,
  costop BLOB, costop_p50 INT UNSIGNED, costop_p95 INT UNSIGNED, costop_p99 INT UNSIGNED, costop_max INT UNSIGNED, costop_n INT UNSIGNED,
  active BLOB, active_p50 INT UNSIGNED, active_p95 INT UNSIGNED, active_p99 INT UNSIGNED, active_max INT UNSIGNED, active_n INT UNSIGNED,
  swapped BLOB, swapped_p50 INT UNSIGNED, swapped_p95 INT UNSIGNED, swapped_p99 INT UNSIGNED, swapped_max INT UNSIGNED, swapped_n INT UNSIGNED,
  maxlimited BLOB, maxlimited_p50 INT UNSIGNED, maxlimited_p95 INT UNSIGNED, maxlimited_p99 INT UNSIGNED, maxlimited_max INT UNSIGNED, maxlimited_n INT UNSIGNED,
  PRIMARY KEY (vc_uuid, vm_uuid, utc_day, step_seconds),
  KEY vm_metric_latest (vc_uuid, step_seconds, vm_uuid, last_sample),
  KEY vm_metric_age (utc_day), KEY vm_metric_points (has_points, utc_day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

INSERT IGNORE INTO schema_version (component, version, applied_at) VALUES ('vm_metrics', 1, UTC_TIMESTAMP());
GRANT SELECT ON site_reports.schema_version TO 'report_writer'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON site_reports.vm_metric_day TO 'report_writer'@'%';
GRANT SELECT ON site_reports.schema_version TO 'report_reader'@'%';
GRANT SELECT ON site_reports.vm_metric_day TO 'report_reader'@'%';
```

**Operations > VI & NetApp** reads `vm_metric_day` live (no process cache, no auto-refresh) with a fixed number of
bounded SQL statements per vCenter for the list view, stored daily series for 7/30/100-day charts, and single-day
5-minute points for day drill-down.

### Aria VM history

[VM - import Aria history](VMWARE.md#vm-history-from-aria-operations) creates `vm_metric_aria_day`
on Import. Component `vm_metrics_aria` has its own version 1 and writer lock. The columns, primary key,
packing and summaries are the same as [VM performance history](#vm-performance-history).
The interval is always 300 seconds. Percentages use hundredths, CPU uses MHz, active and consumed memory KB.
The name comes from current inventory. `cpus` and `memory_mb` hold the size that day when Aria gave one
whole value all day, else NULL ("size unknown": right-sizing then uses no percentage of that day).
Unavailable counters stay NULL. No credential or token is stored. One UTC day commits as one transaction.
The version row is written before the table, so an interrupted first Import never leaves a table without
it. A doubtful Aria table is left out of right-sizing with one info line; the collector's history stays in use.
The same 100-day point and 400-day summary defaults apply separately to this table.

Right-sizing selects one source per vCenter UUID, VM instance UUID and UTC day. Five-minute collector
points win, then Aria points, then a gap. A summary alone cannot claim a day. Coarser collector data
stays separate. Sites without Aria need no change.

For a restricted writer with the collector schema above, a database administrator can run the following
once and set `vm_metrics_db_create: false`. Use the site's existing account names and host parts.
The report reader also needs SELECT on `schema_version`.

```sql
CREATE TABLE IF NOT EXISTS vm_metric_aria_day LIKE vm_metric_day;
INSERT IGNORE INTO schema_version (component, version, applied_at) VALUES ('vm_metrics_aria', 1, UTC_TIMESTAMP());
GRANT SELECT, INSERT, UPDATE, DELETE ON site_reports.vm_metric_aria_day TO 'report_writer'@'%';
GRANT SELECT ON site_reports.vm_metric_aria_day TO 'report_reader'@'%';
```

### VM right-sizing results

[VM - right-sizing report](VMWARE.md#the-vm-right-sizing-report) saves its per-VM answer into
`vm_rightsize_result` when `vm_rightsize_db_write` is `true` and a **Report database** credential is
attached. Component `vm_rightsize` uses `schema_version` version 1. The **Right-sizing** tab on
**Operations > VI & NetApp** reads this table live (`GET /api/ops/rightsize`) and marks results older
than 36 hours as stale. The VM sheet on the **VMware** tab reads the stored result for that single VM
through the same reader and links to `#rightsize/vm/<id>`.

Only a full run with an instance UUID for every VM updates the tab. A restricted run or a missing
UUID leaves the last full results in place and prints one job line. The report still runs as usual.
For each vCenter read successfully, the writer replaces the results and records the run in
`vm_rightsize_run` in one transaction, even if no VMs are powered on. A run with an earlier or equal
start time cannot replace those results. On the first write to an older database, the newest saved
row supplies the previous run time. A write failure logs **SA-RIGHT-02** without failing the report.

Settings: `vm_rightsize_db_write` (default `true`) turns saving on or off; `vm_rightsize_db_create`
(default `true`) creates missing tables and the version row. With creation off, add the run table
and its writer grant before the next full run. The portal only needs to read the result table.

```sql
CREATE TABLE IF NOT EXISTS vm_rightsize_result (
  vc_uuid VARCHAR(64) NOT NULL,
  vm_key VARCHAR(128) NOT NULL,
  vm_uuid VARCHAR(64) NOT NULL DEFAULT '',
  vm_moref VARCHAR(64) NOT NULL DEFAULT '',
  vcenter VARCHAR(255) NOT NULL,
  datacenter VARCHAR(255) NOT NULL DEFAULT '',
  cluster VARCHAR(255) NOT NULL DEFAULT '',
  esxi_host VARCHAR(255) NOT NULL DEFAULT '',
  name VARCHAR(255) NOT NULL,
  guest_os VARCHAR(255) NOT NULL DEFAULT '',
  windows TINYINT NOT NULL DEFAULT 0,
  verdict VARCHAR(32) NOT NULL,
  next_step VARCHAR(32) NOT NULL,
  confidence VARCHAR(16) NOT NULL DEFAULT '',
  cpus_now INT NOT NULL,
  cpus_suggested INT NOT NULL,
  cpus_held INT,
  mem_gb_now DOUBLE NOT NULL,
  mem_gb_suggested DOUBLE NOT NULL,
  mem_gb_held DOUBLE,
  freed_vcpus INT NOT NULL DEFAULT 0,
  freed_gb DOUBLE NOT NULL DEFAULT 0,
  cpu_p95 DOUBLE,
  cpu_peak DOUBLE,
  ready_p95 DOUBLE,
  mem_p95 DOUBLE,
  consumed_gb_p95 DOUBLE,
  balloon_mb_max DOUBLE,
  swapped_mb_max DOUBLE,
  cpu_busy_days INT,
  mem_busy_days INT,
  taken_back TINYINT NOT NULL DEFAULT 0,
  check_guest TINYINT NOT NULL DEFAULT 0,
  limited TINYINT NOT NULL DEFAULT 0,
  watch_flags VARCHAR(32) NOT NULL DEFAULT '',
  cpu_limit_mhz BIGINT,
  cpu_hot_add TINYINT NOT NULL DEFAULT 0,
  mem_hot_add TINYINT NOT NULL DEFAULT 0,
  history_source VARCHAR(32) NOT NULL DEFAULT 'none',
  days_used DOUBLE NOT NULL DEFAULT 0,
  collector_days INT NOT NULL DEFAULT 0,
  aria_days INT NOT NULL DEFAULT 0,
  aria_left_out INT NOT NULL DEFAULT 0,
  window_days INT NOT NULL DEFAULT 60,
  history_since VARCHAR(16) NOT NULL DEFAULT '',
  reason TEXT NOT NULL,
  detail_json MEDIUMTEXT,
  run_id CHAR(36) NOT NULL,
  run_at DATETIME(6) NOT NULL,
  PRIMARY KEY (vc_uuid, vm_key),
  KEY vm_rs_run (run_at),
  KEY vm_rs_step (next_step, cluster)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

The run table, the version row and the grants:

```sql
CREATE TABLE IF NOT EXISTS vm_rightsize_run (
  vc_uuid VARCHAR(64) NOT NULL,
  run_at DATETIME(6) NOT NULL,
  run_id CHAR(36) NOT NULL,
  PRIMARY KEY (vc_uuid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
INSERT IGNORE INTO schema_version (component, version, applied_at) VALUES ('vm_rightsize', 1, UTC_TIMESTAMP());
GRANT SELECT, INSERT, UPDATE, DELETE ON site_reports.vm_rightsize_result TO 'report_writer'@'%';
GRANT SELECT, INSERT, DELETE ON site_reports.vm_rightsize_run TO 'report_writer'@'%';
GRANT SELECT ON site_reports.vm_rightsize_result TO 'report_reader'@'%';
```

## The outage watch's last email (1.118.8)

*VM - outage watch* emails at most once per 30 minutes. For that it must know when it last emailed. It reads that
from AAP (the **Red Hat Ansible Automation Platform** credential, [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md)). When
AAP cannot be read, it reads it here. Each run keeps it here while the credential is attached, so it is current.

1. Add the **Report database** credential with the writer, `report_writer`, to the template *VM - outage watch*.
   The writer also works for the outage review's reads. With the reader `report_reader` (as since 1.116.1), the
   watch cannot make the table, so it neither reads nor keeps the state - unless the table and the grant below are
   made by hand.
2. Launch it. The first run makes the table `vm_watch_email_state`.

| | |
|---|---|
| What a run writes | one row per job template: the last email's time and conditions (JSON, a few KB at most), after the email went |
| What a read checks | that a write works (written and rolled back). A login with SELECT only counts as no database |
| A database that stops answering | given up after 20 seconds, before the email |
| What a run deletes | nothing: the row is replaced |
| When the database is down | a run that needs it (AAP not readable) warns in the job output. Then, only a critical condition is emailed, in the first 15 minutes of each 30 |
| A dry run (Check) | reads, writes nothing |
| Turning it off | `vm_watch_email_db: false`, or take the credential off the template |
| Removing it | `DROP TABLE vm_watch_email_state;` and `DELETE FROM schema_version WHERE component = 'vm_watch_email';` |

The table holds host, datastore and VM names of the conditions, and times. No passwords.

**By hand.** If the writer may not create tables, make the table once as root, in `site_reports`. The writer then needs
SELECT, INSERT and UPDATE on it. To keep `report_reader` on the watch instead, also run
`GRANT INSERT, UPDATE ON site_reports.vm_watch_email_state TO 'report_reader'@'%';`. The first statement is the one of
*Making the tables by hand*; it may run again.

<!-- the statements: site_vm_watch_email_db.ddl(), word for word (tests/test_vm_watch_email.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS vm_watch_email_state (
  template BIGINT NOT NULL PRIMARY KEY,
  job BIGINT NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL,
  state MEDIUMTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('vm_watch_email', 1, UTC_TIMESTAMP());
```
<!-- end of the outage watch statements -->

| Setting | Default | What it does |
|---|---|---|
| `vm_watch_email_db` | `true` | Keep the state here when the template has the credential |
| `vm_watch_email_min_minutes` | `30` | At most one email per this many minutes. `0`: no limit |

## The VM placement history (1.116.6)

The outage review names the VMs on a lost datastore or host as they were when the outage began, also for a past
outage. The job *VMware - VM placement snapshot* keeps that history here ([VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md#the-vms-of-a-past-outage)).

1. Make the template *VMware - VM placement snapshot* (`playbooks/vmware_placement_snapshot.yml`) with a **VMware
   vCenter** credential (read-only is enough) and the **Report database** credential (the writer's). No Limit.
   Turn **off** *Enable concurrent jobs*.
2. Schedule it every 60 minutes.
3. Launch it once. The first run makes the tables `vm_placement` and `vm_placement_run` and keeps a whole snapshot.

| | |
|---|---|
| What a run writes | per vCenter (the whole vCenter, each stamped with the end of its own read), the VMs new or changed since the last run (`C`) and those gone (`G`); the first run of each day (UTC) writes every VM (`F`). One `vm_placement_run` row per run and vCenter |
| A VM's row | its name, host and the host's ID, cluster, datastores and their IDs (JSON lists, from the VM's files) and power state, keyed by vCenter, VM ID (moref) and time. A lost host or datastore is matched by its ID; by name only when the name means one object |
| How much | about 150 bytes a row. 2,000 VMs: 2,000 rows a day plus the changes; 400 days: about 1 million rows |
| What a run deletes | the rows older than `vm_placement_days` (400), from the oldest whole snapshot still inside them |
| As of a time | the newest whole snapshot at or before it, with the changes after it up to that time |
| When the database is down | one warning in the job output. The job stays green; the next run tries again |
| A dry run (Check) | reads vCenter, writes nothing |
| Who reads it | the outage review (`site_vm_placement_read`, the reader's `GRANT SELECT` is enough) |
| Removing it | `DROP TABLE vm_placement, vm_placement_run;` and `DELETE FROM schema_version WHERE component = 'vm_placement';` |

**By hand.** If the writer may not create tables, set `vm_placement_db_create: false` and make the tables once as
root, in `site_reports`. The writer then needs SELECT, INSERT and DELETE.

<!-- the statements: site_vm_placement.ddl(), word for word (tests/test_vm_placement.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS vm_placement_run (
  vcenter VARCHAR(255) NOT NULL,
  at DATETIME NOT NULL,
  whole TINYINT NOT NULL,
  vms INT NOT NULL,
  kept INT NOT NULL,
  job BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (vcenter, at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS vm_placement (
  vcenter VARCHAR(255) NOT NULL,
  at DATETIME NOT NULL,
  vm_moid VARCHAR(64) NOT NULL,
  kind CHAR(1) NOT NULL,
  name VARCHAR(255) NULL,
  host VARCHAR(255) NULL,
  host_moid VARCHAR(64) NULL,
  cluster VARCHAR(255) NULL,
  datastores TEXT NULL,
  datastore_moids TEXT NULL,
  power VARCHAR(32) NULL,
  PRIMARY KEY (vcenter, vm_moid, at),
  KEY vm_placement_at (vcenter, at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('vm_placement', 1, UTC_TIMESTAMP());
```
<!-- end of the VM placement statements -->

| Setting | Default | What it does |
|---|---|---|
| `vm_placement_days` | `400` | Delete older rows. `0`: never. A review of an older outage says the VMs were not read |
| `vm_placement_db_create` | `true` | Make the tables on the first run |
| `vm_placement_db_timeout` | `10` | Seconds to connect |

## The SolarWinds snapshot (1.96.0)

The job *SolarWinds - snapshot* reads SolarWinds every 10 minutes and keeps one whole copy here. The reports then read
this database, not SolarWinds. A page that needs SolarWinds answers in a few milliseconds, and SolarWinds is asked once
per run instead of once per report.

1.97.0 and 1.113.0: the health checks, troubleshoot and the VMware alarms reports show what SolarWinds sees of their hosts
([SOLARWINDS_REPORTS.md](SOLARWINDS_REPORTS.md)). They read with the reader account, `report_reader`.

### Set it up

1. Make the job template *SolarWinds - snapshot* (`playbooks/solarwinds_snapshot.yml`). *AAP - set up job templates*
   makes it from the catalog.
2. Attach two credentials: **SolarWinds (read-only)** and **Report database** (the writer, `report_writer`).
3. Turn **off** *Enable concurrent jobs*.
4. Launch it. The first run makes the tables.
5. The job output says `Snapshot 1 kept.` and what it holds.
6. Add a schedule: every 10 minutes. 5 to 15 minutes all work.

A run takes about as long as SolarWinds needs for its queries: about a minute for 1,000 nodes.

### What a run keeps

| Table | One row per |
|---|---|
| `sw_snapshot` | run: when, how long, how many queries, the counts, ok or the reason it failed |
| `sw_node` | node: name, DNS, IP, the other IPs, status, last poll, CPU, memory, vendor, model, location, custom properties (JSON) |
| `sw_link` | NPM topology connection: the two nodes and their interfaces |
| `sw_link_day` | link per UTC day per Orion, with its snapshot ID and the IDs and names of both nodes and interfaces |
| `sw_interface` | interface on a link: speed, % in and out, status, errors and discards this hour and today |
| `sw_alert_active` | active alert: its name, severity, when it was raised, its message, its object and node |
| `sw_event` | event: when, its kind, its node and object, its message |
| `sw_app` | SAM application: its node, its status, and how many components it has and how many are not up |
| `sw_component` | SAM component that is not up: its application, status, statistic and message |
| `sw_volume` | volume: its node, size, used and % used |
| `sw_vim_host` | VIM host: its node, cluster, state, CPU and memory, VMs, its vCenter (1.113.0) |
| `sw_vim_vm` | VIM VM: its host, power state, CPU, memory and IP |

Each table asks only for the columns this Orion has. A module it does not have is said in the job output, not an
error. For example, no SAM: *Not on this Orion: SAM's applications*.

Never kept: a node's SNMP communities, the license key, who acknowledged an alert, any note.

### Replace by snapshot

Each run is one snapshot, written in one transaction. A report reads the newest snapshot with `ok = 1`, so it always
sees one whole read, never half of one.

- The state tables keep the last `solarwinds_db_keep_snapshots` (12, one hour at a run every 5 minutes).
- 1.118.7: each Orion's first whole snapshot with links on a UTC day copies them into `sw_link_day`. An outage review
  can read the node and interface names seen that day even after an Orion rebuild reuses the IDs. Daily copies are
  kept for `solarwinds_db_link_days` (400 days by default, 0 = always). At 2,000 links that is 2,000 rows a day.
  1.122.2: "whole" means every link read, no node left out by `solarwinds_snapshot_max_nodes`, and the links' interfaces read; a
  snapshot that is not whole leaves the day open for the next one.
  Allowing about 375 bytes per row including indexes, 2,000 × 400 × 375 bytes is about 0.3 GB. Name lengths affect size.
- The rows of `sw_snapshot` itself are kept `solarwinds_db_keep_days` (400). They are a cheap trend of the counts.
- `sw_event` is one row per SolarWinds event, with the SolarWinds it came from (`orion`, its address's host and port).
  - The first run reads the last `solarwinds_event_hours` (24).
  - Later runs read every event after the newest kept, however long the job was away (1.96.1).
  - Every event of the last 10 minutes before the newest kept is read again, however many there are. SolarWinds may
    write an event late (1.96.2).
  - Events are read page by page by their EventID. An event SolarWinds deletes meanwhile never makes the next page
    skip one (1.96.2).
  - Each SolarWinds has its own newest event. A new address loses nothing.
  - A SolarWinds rebuilt at the same address counts its events from 1 again. The job sees its newest EventID below
    the newest kept. It then reads that SolarWinds' events by their time and keeps them under `orion#2`, and says so.
    The events kept before stay as they were. `events_between()` gives both (1.96.2).
  - Events are kept `solarwinds_db_event_days` (400), so ticket insights can ask whether SolarWinds saw an incident
    coming. A gap older than that is said in the job output. 3,000 events a day for 400 days take under 1 GB.
- Two runs never write at once: a run takes a database lock first. Another run holding it: this one keeps nothing,
  says so, and stays green. It is red when the newest whole snapshot is older than `solarwinds_db_max_age`: a run may
  be stuck.
- A run whose database session closed while it read SolarWinds loses its lock. When another run wrote a snapshot
  meanwhile, this run keeps nothing: its read is the older one. It says so and stays green (1.96.2).

Why not deltas: a report would then have to rebuild the state. A snapshot is about 10,000 rows for 1,000 nodes, which
the database writes in a second.

### When something fails

| | |
|---|---|
| SolarWinds not reached | the job is red. A row in `sw_snapshot` says so (`ok = 0`, the reason). The reports go on with the last whole snapshot |
| SolarWinds does not say which columns it has (`Metadata.Property` fails, or lists none for `Orion.Nodes`) | the same: red, a row with `ok = 0`. Without them the sites and points would be lost |
| The database not reached | the job is red, with what to change |
| A part not read (alerts, SAM) | said in the job output, the rest is kept, green |
| A snapshot older than `solarwinds_db_max_age` (20 min) | a report reads SolarWinds itself and says why |
| A snapshot of another SolarWinds address than the report's | the same |
| `solarwinds_db_max_age: 0` | a report reads SolarWinds itself and does not ask the database |
| Deleting the older rows fails | the snapshot is kept, a warning says so, the next run tries again |
| A dry run (Check) | reads SolarWinds and the database, writes nothing |

Is it writing? As `report_reader`:

```sql
SELECT snap_id, read_at, ok, nodes, nodes_down, alerts, seconds, error FROM sw_snapshot ORDER BY snap_id DESC LIMIT 5;
```

### How a report reads it

The SolarWinds snapshot reader is `plugins/module_utils/site_swis_db.py`.

- `answer()` gives the same dict `site_swis.collect()` gives, from the snapshot when it is new
  enough, else from SolarWinds itself. It adds `snapshot_at`, `age_seconds` and `source` (`db-snapshot` or
  `swis-live`). A test keeps the two dicts equal.
- `nodes_for()`, `alerts_for()`, `apps_for()` and `events_between()` are for the other reports. A host is matched by
  its short name, its DNS name or its IP.
- 1.118.7: `links_on(conn, day, orion="")` reads up to 50,000 daily links, ordered by Orion and sequence.
  Give an Orion's host-and-port key to read only its links.
- `apps_for()` gives each node's SAM applications with their components that are not up, and how many each has ("2 of
  9 down"). On an Orion without SAM it gives none, and `part_note(snapshot, "app")` says so.
- 1.96.1: `apps_live(client, node_ids)` and `alerts_live(client, node_ids)` read the same from SolarWinds itself, for
  those nodes only. A report uses them when there is no report database. They give exactly what `apps_for()` and
  `alerts_for()` give (a test checks it), so a report has one shape to draw.
- 1.96.1: `interfaces_for(conn, snap_id, node_ids)` gives the interfaces the snapshot has on those nodes: status, speed,
  % in and out, errors and discards in the last hour. The snapshot keeps only the interfaces on NPM's links, so a
  server's network card is often not there.
- 1.96.1: `nodes_for_all(conn, snap_id, names)` gives every node that matches a name or an IP, not only the first. A
  report can then see two nodes with the same short name (in two domains), or one address on several nodes (a
  cluster's). Each row says how it matched: `name`, `ip`, or `other ip` (one of the node's other addresses).

- 1.97.0: `volumes_for()`, `ports_for()`, `vim_for()` and `node_details()` are for the health checks, troubleshoot and
  the alarms reports. `ports_for()` gives the switch port at the other end of each of a node's links. `vim_for()` gives
  VIM's own status of a host or VM by its full name, in the job's vCenter (1.113.0).

The indexes are for those reads: a node by name or IP, a node's interfaces, alerts, applications and volumes, and the
events of a time window or a node.

### By hand

If the writer may not create tables, set `solarwinds_db_create: false` and make the tables once as root, in
`site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE. The first statement is the one of *Making the
tables by hand*. It may run again.

1.118.7: for existing by-hand tables, run only the `CREATE TABLE IF NOT EXISTS sw_link_day` statement below.
Until then, each job keeps its snapshot and reports that the daily topology copy is off.

Removing it: `DROP TABLE` each table above, then `DELETE FROM schema_version WHERE component = 'solarwinds';`.

<!-- the statements: site_swis_db.ddl(), word for word (tests/test_solarwinds_snapshot.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_snapshot (
  snap_id BIGINT NOT NULL AUTO_INCREMENT,
  read_at DATETIME NOT NULL,
  finished_at DATETIME NULL,
  job BIGINT NOT NULL DEFAULT 0,
  ok TINYINT NOT NULL DEFAULT 0,
  orion VARCHAR(255) NOT NULL DEFAULT '',
  error VARCHAR(1000) NULL,
  seconds DECIMAL(8,1) NULL,
  queries INT NULL,
  nodes INT NULL,
  nodes_down INT NULL,
  nodes_warning INT NULL,
  links INT NULL,
  interfaces INT NULL,
  alerts INT NULL,
  events INT NULL,
  apps INT NULL,
  apps_down INT NULL,
  components INT NULL,
  volumes INT NULL,
  vim_hosts INT NULL,
  vim_vms INT NULL,
  core MEDIUMTEXT NULL,
  not_read MEDIUMTEXT NULL,
  PRIMARY KEY (snap_id),
  KEY sw_snapshot_ok (ok, snap_id),
  KEY sw_snapshot_read_at (read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_node (
  snap_id BIGINT NOT NULL,
  node_id BIGINT NOT NULL,
  seq INT NOT NULL,
  name VARCHAR(512) NOT NULL,
  name_key VARCHAR(255) NOT NULL,
  dns VARCHAR(512) NULL,
  ip VARCHAR(64) NULL,
  ips TEXT NULL,
  status_code INT NULL,
  status_text VARCHAR(512) NULL,
  unmanaged TINYINT NOT NULL DEFAULT 0,
  vendor VARCHAR(255) NULL,
  model VARCHAR(255) NULL,
  location VARCHAR(512) NULL,
  resp DOUBLE NULL,
  loss DOUBLE NULL,
  cpu_pct DOUBLE NULL,
  mem_pct DOUBLE NULL,
  last_poll DATETIME NULL,
  last_boot DATETIME NULL,
  kind VARCHAR(64) NULL,
  os_version VARCHAR(255) NULL,
  wm_lat DOUBLE NULL,
  wm_lon DOUBLE NULL,
  props MEDIUMTEXT NULL,
  PRIMARY KEY (snap_id, node_id),
  KEY sw_node_name (snap_id, name_key),
  KEY sw_node_status (snap_id, status_code),
  KEY sw_node_ip (snap_id, ip)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_link (
  snap_id BIGINT NOT NULL,
  seq INT NOT NULL,
  src_node BIGINT NULL,
  src_if BIGINT NULL,
  dst_node BIGINT NULL,
  dst_if BIGINT NULL,
  PRIMARY KEY (snap_id, seq),
  KEY sw_link_src (snap_id, src_node),
  KEY sw_link_dst (snap_id, dst_node)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_link_day (
  day DATE NOT NULL,
  orion VARCHAR(255) NOT NULL,
  seq INT NOT NULL,
  snap_id BIGINT NOT NULL,
  src_node BIGINT NULL,
  src_if BIGINT NULL,
  dst_node BIGINT NULL,
  dst_if BIGINT NULL,
  src_name VARCHAR(512) NULL,
  src_name_key VARCHAR(255) NULL,
  src_if_name VARCHAR(512) NULL,
  dst_name VARCHAR(512) NULL,
  dst_name_key VARCHAR(255) NULL,
  dst_if_name VARCHAR(512) NULL,
  PRIMARY KEY (orion, day, seq),
  KEY sw_link_day_src (orion, day, src_name_key),
  KEY sw_link_day_dst (orion, day, dst_name_key),
  KEY sw_link_day_date (day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_interface (
  snap_id BIGINT NOT NULL,
  interface_id BIGINT NOT NULL,
  seq INT NOT NULL,
  node_id BIGINT NULL,
  name VARCHAR(512) NULL,
  caption VARCHAR(512) NULL,
  speed DOUBLE NULL,
  in_pct DOUBLE NULL,
  out_pct DOUBLE NULL,
  in_bps DOUBLE NULL,
  out_bps DOUBLE NULL,
  status INT NULL,
  oper_status INT NULL,
  admin_status INT NULL,
  in_errors_hour DOUBLE NULL,
  out_errors_hour DOUBLE NULL,
  in_discards_hour DOUBLE NULL,
  out_discards_hour DOUBLE NULL,
  in_errors_today DOUBLE NULL,
  out_errors_today DOUBLE NULL,
  PRIMARY KEY (snap_id, interface_id),
  KEY sw_interface_node (snap_id, node_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_alert_active (
  snap_id BIGINT NOT NULL,
  alert_active_id BIGINT NOT NULL,
  alert_id BIGINT NULL,
  name VARCHAR(512) NULL,
  severity INT NULL,
  triggered_at DATETIME NULL,
  message VARCHAR(1000) NULL,
  acknowledged TINYINT NULL,
  entity_type VARCHAR(255) NULL,
  entity_caption VARCHAR(512) NULL,
  node_id BIGINT NULL,
  node_caption VARCHAR(512) NULL,
  PRIMARY KEY (snap_id, alert_active_id),
  KEY sw_alert_node (snap_id, node_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_event (
  orion VARCHAR(255) NOT NULL,
  event_id BIGINT NOT NULL,
  event_time DATETIME NOT NULL,
  node_id BIGINT NULL,
  net_object_type VARCHAR(32) NULL,
  net_object_id BIGINT NULL,
  event_type INT NULL,
  type_name VARCHAR(255) NULL,
  message VARCHAR(1000) NULL,
  acknowledged TINYINT NULL,
  snap_id BIGINT NOT NULL,
  PRIMARY KEY (orion, event_id),
  KEY sw_event_time (orion, event_time),
  KEY sw_event_node (orion, node_id, event_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_app (
  snap_id BIGINT NOT NULL,
  app_id BIGINT NOT NULL,
  node_id BIGINT NULL,
  name VARCHAR(512) NULL,
  status INT NULL,
  status_text VARCHAR(512) NULL,
  unmanaged TINYINT NULL,
  components INT NULL,
  components_not_up INT NULL,
  PRIMARY KEY (snap_id, app_id),
  KEY sw_app_node (snap_id, node_id),
  KEY sw_app_status (snap_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_component (
  snap_id BIGINT NOT NULL,
  component_id BIGINT NOT NULL,
  app_id BIGINT NULL,
  name VARCHAR(512) NULL,
  kind VARCHAR(255) NULL,
  status INT NULL,
  status_text VARCHAR(512) NULL,
  value DOUBLE NULL,
  message VARCHAR(1000) NULL,
  PRIMARY KEY (snap_id, component_id),
  KEY sw_component_app (snap_id, app_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_volume (
  snap_id BIGINT NOT NULL,
  volume_id BIGINT NOT NULL,
  node_id BIGINT NULL,
  caption VARCHAR(512) NULL,
  kind VARCHAR(255) NULL,
  size_bytes DOUBLE NULL,
  used_bytes DOUBLE NULL,
  used_pct DOUBLE NULL,
  status INT NULL,
  PRIMARY KEY (snap_id, volume_id),
  KEY sw_volume_node (snap_id, node_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_vim_host (
  snap_id BIGINT NOT NULL,
  host_id BIGINT NOT NULL,
  node_id BIGINT NULL,
  name VARCHAR(512) NULL,
  name_key VARCHAR(255) NULL,
  cluster VARCHAR(512) NULL,
  status INT NULL,
  connection_state VARCHAR(64) NULL,
  power_state VARCHAR(64) NULL,
  cpu_pct DOUBLE NULL,
  mem_pct DOUBLE NULL,
  vm_count INT NULL,
  vm_running INT NULL,
  product VARCHAR(255) NULL,
  vcenter VARCHAR(512) NULL,
  PRIMARY KEY (snap_id, host_id),
  KEY sw_vim_host_name (snap_id, name_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS sw_vim_vm (
  snap_id BIGINT NOT NULL,
  vm_id BIGINT NOT NULL,
  host_id BIGINT NULL,
  node_id BIGINT NULL,
  name VARCHAR(512) NULL,
  name_key VARCHAR(255) NULL,
  power_state VARCHAR(64) NULL,
  status INT NULL,
  cpu_pct DOUBLE NULL,
  mem_pct DOUBLE NULL,
  ip VARCHAR(64) NULL,
  guest_state VARCHAR(64) NULL,
  PRIMARY KEY (snap_id, vm_id),
  KEY sw_vim_vm_name (snap_id, name_key),
  KEY sw_vim_vm_host (snap_id, host_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('solarwinds', 2, UTC_TIMESTAMP());
```
<!-- end of the SolarWinds statements -->

### From an older release, by hand

1.113.0 adds one column, the vCenter of each VIM host (schema version 2). The first run of *SolarWinds - snapshot*
adds it. With `solarwinds_db_create: false`, add it once as root, in `site_reports`:

<!-- the upgrade: site_swis_db.upgrade_ddl(), word for word (tests/test_solarwinds_snapshot.py checks it) -->
```sql
ALTER TABLE sw_vim_host ADD COLUMN vcenter VARCHAR(512) NULL;
UPDATE schema_version SET version = 2, applied_at = UTC_TIMESTAMP() WHERE component = 'solarwinds' AND version < 2;
```
<!-- end of the SolarWinds upgrade -->

Until then the snapshot is written without it and says so. The VMware alarms reports then use no VIM node link.


| Setting | Default | What it does |
|---|---|---|
| `solarwinds_snapshot_properties` | `all` | The node custom properties kept, or a list of names |
| `solarwinds_snapshot_skip_properties` | `[]` | Custom properties never kept, for example one that names a person |
| `solarwinds_snapshot_parts` | all nine | The other tables read: `node`, `ip`, `iface`, `alert`, `event`, `app`, `component`, `volume`, `vim` |
| `solarwinds_snapshot_max_nodes` | `20000` | Nodes read at most |
| `solarwinds_snapshot_max_rows` | `50000` | Rows of any other table at most |
| `solarwinds_event_hours` | `24` | The first run's events: this many hours back |
| `solarwinds_db_create` | `true` | Make the tables on the first run |
| `solarwinds_db_keep_snapshots` | `12` | Whole snapshots kept |
| `solarwinds_db_keep_days` | `400` | Days the snapshot rows (the counts) are kept. `0`: always |
| `solarwinds_db_event_days` | `400` | Days events are kept. `0`: always |
| `solarwinds_db_link_days` | `400` | Days daily topology is kept. `0`: always |
| `solarwinds_db_max_age` | `20` | Minutes a snapshot may be old for a report. In all.yml: every report reads it. `0`: never the snapshot |

## ACT's answer cache (1.136.0)

The jobs that ask ACT in batches on the AAP side keep each answer here: the log analysis, the VMware alarms ACT
analysis, and the capacity and right-sizing analyses. A later run that asks the same question takes the kept answer.
ACT is not asked, and the model is not reached at all when every answer is kept.

1. Add the **Report database** credential (the writer's) to the template.
2. Launch it. The first run makes the table `act_answer_cache` and keeps its answers.
3. The job output says `ACT answer cache: N answer(s) from it, N kept for the next runs, N expired deleted.`

The same question means the same evidence, the same prompt, the same provider, model and model URL, and the same job
kind. They are the ones ACT uses: a provider, model or URL in `site_act_env` or the execution environment counts. The evidence counts as ACT read it: after it
was cut to its size.

With model tiers (1.137.0, `site_act_worker_model`; [ADDING_ACT.md](ADDING_ACT.md), *Model tiers*), each answer is kept
under the model that gave it: the worker's and the smart model's are two questions, and the smart model's verdict a
third. A worker's answer that was unsure is kept too, and the next run still asks the smart model about it (or takes
the smart model's kept answer).

The log analysis compares its patterns instead: each pattern's level, source, signature and hosts, and its count as
a band (1, 2-9, 10-99 ...), and its example lines without their times and dates. Also the team's question and the
site's instructions. So the same log set a day later finds its answer, but `HTTP 401` and `HTTP 503` are two questions. For the VMware analyses, other times or counts in the evidence make
a new question.

| | |
|---|---|
| What a run keeps | per question, ACT's analysis only: its JSON between the markers, with any password, key or URL query it quotes removed. Not ACT's other words |
| What is not kept | an answer the job cannot read, or one that leaves an item out or says nothing about it |
| The key | a sha256 of the provider, model, model URL, prompt version, job kind, task and evidence. No text of the evidence |
| How long | `site_act_cache_ttl_days` (7), or per job kind in `site_act_cache_ttl_days_by`. A shorter setting holds for answers kept under a longer one |
| What a run deletes | the answers that expired |
| On the report | *N of M answer(s) from an earlier run (the date UTC; site_act_cache).* |
| When the database is down | one line in the job output. ACT is asked, as without the cache. The job stays green |
| A dry run (Check) | reads, writes nothing |
| Turning it off | `site_act_cache: false`, or take the credential off the template |
| Removing it | `DROP TABLE act_answer_cache;` and `DELETE FROM schema_version WHERE component = 'act_cache';` |

The kept analysis can quote the evidence ACT read: host and service names, messages from the logs and alarms. It is
the same text the report shows. The ticket insights' own cache (*The ACT cache*, above) is apart from this one.

**By hand.** If the writer may not create tables, set `site_act_cache_create: false` and make the table once as root,
in `site_reports`. The writer then needs SELECT, INSERT, UPDATE and DELETE. The first statement is the one of
*Making the tables by hand*; it may run again.

<!-- the statements: site_act_cache.ddl(), word for word (tests/test_site_act_ask.py checks it) -->
```sql
CREATE TABLE IF NOT EXISTS schema_version (
  component VARCHAR(64) NOT NULL PRIMARY KEY,
  version INT NOT NULL,
  applied_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
CREATE TABLE IF NOT EXISTS act_answer_cache (
  cache_key CHAR(64) NOT NULL,
  job_kind VARCHAR(64) NOT NULL,
  prompt_version VARCHAR(32) NOT NULL,
  model VARCHAR(128) NOT NULL,
  created DATETIME NOT NULL,
  expires DATETIME NOT NULL,
  answer MEDIUMTEXT NOT NULL,
  PRIMARY KEY (cache_key),
  KEY act_answer_cache_expires (expires)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
```

```sql
INSERT INTO schema_version (component, version, applied_at) VALUES ('act_cache', 1, UTC_TIMESTAMP());
```
<!-- end of the answer cache statements -->

| Setting | Default | What it does |
|---|---|---|
| `site_act_cache` | `true` | Use the cache when the template has the credential |
| `site_act_cache_ttl_days` | `7` | Days an answer is kept. `0`: no cache |
| `site_act_cache_ttl_days_by` | `{}` | Days per job kind: `log_analysis`, `vm_alarm_act`, `vm_capacity`, `vm_rightsize` |
| `site_act_cache_clear` | `false` | Ask everything again this run, and keep the new answers |
| `site_act_cache_create` | `true` | Make the table on the first run |
| `site_act_cache_timeout` | `10` | Seconds to connect |

## TLS (optional)

The connection is plain TCP by default. MySQL 8.4's `caching_sha2_password` then sends the password encrypted with the
server's RSA key. That needs the Python library `cryptography`, which the all-in-one EE has.

To use TLS, give the server a certificate and tick **Use TLS** on the credential. Paste the CA that signed the
certificate into the credential's CA field, or leave it empty to use the EE's trust store. The certificate must name
the host the credential names.

TLS is not tested end to end in this release: the tests run against a database without TLS, as the setup uses. Check
it on your own server before you rely on it.

## The EE and FIPS

The job needs **PyMySQL** (pure Python) and **cryptography**. Both are in the all-in-one EE (`ee-check` lists them).

On a FIPS host, check the EE before the first run. `ee-check` tries the login's RSA step:

```bash
podman run --rm site-ee-all:3 ee-check | grep -i 'MySQL login'
#   YES  MySQL login without TLS (caching_sha2_password: PyMySQL's RSA step)
```

A `no` means the EE's OpenSSL refuses that step. Then turn on TLS (above): over TLS no RSA step is needed.

`ee-check` also says no for PyMySQL 1.2.1 to 1.2.3 (1.16.0). Their first login after the database restarts fails. Build
the EE again from the current `ee/` files: they ask for PyMySQL 1.2.4 or later.

## Watching it

Use the existing **Database health** job (`docs/MARIADB.md`). Add the container to the STIG Manager host's settings:

```yaml
check_mariadb_containers: [STIG-MANAGER-DB-CONTAINER, report-db]
```

Create the monitoring account in this container too, with the same password (`docs/MARIADB.md`, section 4).

## Backups and retention

Backups are the host's existing process: include the folder `/var/lib/report-db`. The figures are kept for ever. A site
with a few hundred groups adds a few MB a month. The ticket store holds about 2 KB per ticket on disk, for the tickets of the last 800 days.

## When something goes wrong

| The job says | What it means | What to do |
|---|---|---|
| `servicenow_insights_db is true, but the job template has no "Report database" credential` | No credential on the template | Attach it (step 4) |
| `[WARNING]: The report database HOST:3309/site_reports: Can't connect ...` | The database is down, or the firewall blocks this execution node | The report is whole and the job green. Check the container and step 2 |
| `... Access denied for user 'report_writer'` | A wrong password | Fix the credential |
| `... the login needs the cryptography library` | The EE lacks `cryptography` | Use the all-in-one EE, or turn on TLS |
| `... the server wants TLS` | The server requires TLS | Tick **Use TLS** on the credential |
| `... 'NoneType' object has no attribute 'is_auth_switch_request'` | A bug in PyMySQL 1.2.1 to 1.2.3: the first login after the database restarts fails. Since 1.16.0 the job tries once more by itself | Launch again: it works. The lasting fix: build the EE again from the current `ee/` files (PyMySQL 1.2.4 or later) |
| Another application on the host lost its database after the firewall step | The firewall reload dropped podman's network rules | `podman network reload --all` on the host. Nothing needs a restart |
| `STOPPED: the image localhost/mysql:8.4 is not on this host` | The setup script found no image. Nothing was changed | Load and tag it (the steps it printed), then run the script again |
| `STOPPED: SA-REPORTDB-01: ... is a Red Hat (sclorg) database image` | The image runs as user 27 with its data in `/var/lib/mysql/data` (for example `rhel9/mariadb-105`). The setup script does not support it. Nothing was changed | Load the official `docker.io/library/mysql:8.4`, `mysql:8.0` or `mariadb` (10.5 or newer) image, then run the script again with `IMAGE=` naming it |
| `STOPPED: SA-REPORTDB-02: could not read the account ...` | On a rerun the script could not read `mysql.user` in the container (the database stopped, or root's password differs from the env file). Nothing was changed for that account | `podman logs <container>`; check root's password in the env file, then run the script again |
| `kept complete: 2026-10` | A run ending inside a month met that month already complete | Nothing: the complete month is kept |

`servicenow_insights_db_required: true` turns the warnings into a failed job.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `servicenow_insights_db` | `false` | Write the figures and draw the trends |
| `servicenow_insights_db_required` | `false` | `true`: no credential, or the database not reached, fails the job |
| `servicenow_insights_db_create` | `true` | Make the tables and views on the first run. `false`: made by hand (*Making the tables by hand*) |
| `servicenow_insights_db_months` | `12` | The months the trends show |
| `servicenow_insights_trend_metrics` | `[]` | The trends' lines and columns (1.68.2). `[]`: all of them |
| `servicenow_insights_first_contact` | `false` | `true`: first contact shown, on the trends too (1.68.2) |
| `servicenow_insights_db_timeout` | `10` | Seconds to connect |
| `servicenow_insights_backfill_months` | `0` | `> 0`: read and write that many past months, then stop |
| `servicenow_insights_db_check` | `false` | `true`: only check the database, read only, then stop (*Is it writing?*) |
| `servicenow_insights_incremental` | `true` | Keep each ticket and read only what changed (*The ticket store*) |
| `servicenow_insights_full_refresh` | `false` | `true`: this launch reads every ticket again |
| `servicenow_insights_act_cache` | `true` | Keep each description's issue: only new descriptions go to ACT |
| `servicenow_insights_act_cache_clear` | `false` | `true`: this launch asks ACT everything again and replaces the cache |

## Later

A management dashboard (Grafana or another) can read the views as `report_reader`. It is not part of 1.13.0.
