# Setting up the runbooks in AAP, step by step

Every step says **what** you are doing, **why**, the **clicks**, and what you should **see** when it
worked. Works on AAP 2.5 and later. Menu names are from AAP 2.7. Older versions (2.5, 2.6) may word a label or a menu differently: follow the meaning, not the exact word. If you have not yet, read
[START_HERE.md](START_HERE.md) first. It explains the words used here.

## Before you start

You need:

- An AAP account that can create projects, inventories, credentials and templates in your
  organization (an **Organization admin** does it all).
- A **Linux account on the servers** that AAP logs in as, for example `svc_aap`. It needs an SSH
  key and sudo. With `NOPASSWD` sudo, add it to `check_accounts_nopasswd_allowed`, or the
  accounts check will report it.
- A **Git repository at work** that AAP can reach (GitLab, Bitbucket, GitHub Enterprise).
- For ServiceNow: an **API account** (step 10).

## Step 1. Put the repository in your work Git, with your inventory

> **Already have your inventory in AAP?** Then you do not need `inventories/site/`. Push the
> repository without it (skip items 1-3 below), skip step 5, and follow
> [USING_YOUR_AAP_INVENTORY.md](USING_YOUR_AAP_INVENTORY.md) for the groups and settings to add.

**What.** Copy this repository into your work Git, and create your real inventory in it.
(Already pushed an earlier release at work? Update it with `scripts/update-from-release.ps1` in
VS Code, as in [HOW_IT_FITS_TOGETHER.md](HOW_IT_FITS_TOGETHER.md), "Updating the repository at
work". Then skip to step 2.)

**Why.** AAP reads playbooks from Git, never from your laptop. The inventory lives in the same
repository, so host lists and thresholds are versioned and reviewed like code. Every change has
a who, a when and a why.

1. Extract the release zip (right-click → **Extract All**). In the extracted folder, copy the
   folder `inventories\example` and name the copy `inventories\site`.
2. Edit `inventories/site/hosts.yml`. Replace the example host names with yours and keep the
   group names: the playbooks use them. A host can be in several groups.
3. Edit `inventories/site/group_vars/all.yml`. These settings apply to every host: the LDAP
   and SIEM servers each host must reach, the account AAP logs in as (`svc_aap`), and the
   thresholds. Every setting and its default is listed in [VARIABLES_REFERENCE.md](VARIABLES_REFERENCE.md).
   **Two places can hold a setting:** this inventory file (it becomes AAP's *inventory* Variables
   box) and the project's own settings files `playbooks/group_vars/*.yml` (`all.yml` is only
   switched-off placeholders; a few group files, such as `stigman.yml` and `aap.yml`, ship real
   values). If a setting is in both, the project file wins. Use one place per setting:
   [VARIABLES.md](VARIABLES.md) explains the order.
4. Put it in your work Git, with VS Code:
   - Create an empty repository on your Git server (for example `site-automation`) and copy its
     clone URL.
   - In VS Code: **Source Control → Clone Repository** → paste the URL → pick a folder, such as
     `C:\git\site-automation`.
   - Copy everything from the extracted release folder into that folder.
   - In **Source Control**: type a message, click **Commit** (answer *Yes* to "stage all
     changes"), then **Sync Changes** / **Publish Branch**.

   The same from a command line: `git add -A`, `git commit -m "site-automation <version>"`, then `git push`.
5. Note the two values AAP needs in step 4: the **clone URL** (the one you pasted above) and
   the **branch** (shown at the bottom left of VS Code, usually `main`). AAP does not read them
   from your copy; you type them in once.

**You should see** the files in your Git server's web page, including `inventories/site/`.

## Step 2. Credential types

**What.** Teach AAP the kinds of secrets these runbooks use, one form per kind.

**Why.** AAP ships with types for SSH (Machine) and Git (Source Control). The ServiceNow login
and the others are custom. A credential type says which fields the form has and how the secret
reaches the job. Every type here passes it as an **environment variable** in the execution
environment. The playbook must ask for it on purpose, and it never shows in job output or Git.

For each file in `aap/credential_types/` that you need now:

1. **Automation Execution → Infrastructure → Credential Types → Create credential type**.
2. **Name**: the name at the top of the file (for example `ServiceNow API`).
3. **Input configuration**: paste the `inputs:` part of the file, *without* the `inputs:` line.
4. **Injector configuration**: paste the `injectors:` part, *without* the `injectors:` line.
5. Click **Create credential type**.

| File | Name | Needed for |
|---|---|---|
| `report_database.yml` | Report database | the ticket insights' trends, with `servicenow_insights_db: true` - optional ([REPORT_DATABASE.md](REPORT_DATABASE.md)) |
| `servicenow_api.yml` | ServiceNow API | tickets, ServiceNow health (step 10), the weekly activity report ([SERVICENOW_WAR.md](SERVICENOW_WAR.md)), the ticket insights ([SERVICENOW_INSIGHTS.md](SERVICENOW_INSIGHTS.md)) |
| `servicenow_node_stats_login.yml` | ServiceNow node stats login | optional: ServiceNow health on a self-hosted instance whose nodes show their stats page only after a login (`servicenow_node_stats_auth: form`; [SERVICENOW_SETUP.md](SERVICENOW_SETUP.md), "The node stats login") |
| `mariadb_monitor.yml` | MariaDB monitor | the MariaDB check on a containerized database (root login refused there); optional on host installs |
| `keystore_password.yml` | Keystore password | optional: certs check on a PKCS12 keystore |
| `stigman_api.yml` | STIG Manager API | optional: POA&M cross-check with STIG Manager; the STIG drift report's checklist comparison |
| `act_model_key.yml` | ACT model key | later, for ACT ([ADDING_ACT.md](ADDING_ACT.md)): GenAI.mil and Ask Sage keys |
| `act_genai_beta_key.yml` | ACT GenAI beta key | only for ACT with the GenAI.mil beta provider |
| `idm_inventory.yml` | IdM inventory | [IdM inventory](IDM_INVENTORY.md) with a reader, [Linux - join IdM](IDM_JOIN.md) with a separate credential |

**You should see** each new type in the Credential Types list.

## Step 3. Credentials

**What.** Store the actual secrets, once.

**Why.** This is the only place a password or key is kept. Templates point at the credential by
name. Nobody, including you, can read the secret back, and it is never in Git or job output.

**Automation Execution → Infrastructure → Credentials → Create credential**:

| Name | Credential type | Fill in |
|---|---|---|
| Linux ssh (sudo) | Machine | **Username** `svc_aap`, **SSH Private Key**, **Privilege Escalation Method** `sudo` (plus the sudo password if sudo asks for one) |
| site-automation git | Source Control | only if the repository is private: user name and token, or an SSH key |
| ServiceNow API | ServiceNow API | instance URL, API user, password (step 10) |
| MariaDB monitor | MariaDB monitor | the read-only database account, for MariaDB **and MySQL**; needed when the database runs in a container (the ServiceNow database), usually needed for MySQL on a host, optional for MariaDB on a host. See [MARIADB.md](MARIADB.md) for the setup and the account to ask the DBA for |

**You should see** the credentials listed, with secret fields shown as `ENCRYPTED`.

## Step 4. Project

**What.** Tell AAP where the repository is.

**Why.** A project is AAP's copy of the repository. Templates pick their playbook from it.

1. **Automation Execution → Projects → Create project**.
2. **Name** `site-automation`. **Organization**: yours.
3. **Execution environment**: **Minimal execution environment** (`ee-minimal`). These runbooks
   use only modules that come with Ansible itself, so no extra collections or custom execution
   environment are needed (useful on a disconnected network).
4. **Source control type** `Git`. **Source control URL**: from step 1.
   **Source control branch/tag/commit**: `main`. Later, pin a release tag such as `v<version>` (the tags are listed on the repository's Releases page).
   **Source control credential**: `site-automation git` if the repository is private.
5. Tick **Update revision on launch**. Every job then syncs first, so a change you push is used
   right away.
6. Click **Create project**.

**You should see** the project's **Last job status** turn **Successful** after a few seconds. If
it fails, open the sync job: it is almost always the URL, the branch name, or the credential.

## Step 5. Inventory (filled from the repository)

*(Skip this step if your inventory is already in AAP: see
[USING_YOUR_AAP_INVENTORY.md](USING_YOUR_AAP_INVENTORY.md).)*

**What.** Create the `Linux servers` inventory and fill it from `inventories/site/hosts.yml`.

**Why.** Sourcing the inventory from the project brings in hosts, groups and the settings in
`group_vars/`, all at once, and keeps them in step with Git. You do not type hosts into AAP by
hand.

1. **Automation Execution → Infrastructure → Inventories → Create inventory → Create inventory**.
   **Name** `Linux servers`. Click **Create inventory**.
2. Open it → **Sources** tab → **Create source**:
   - **Name** `site inventory from Git`
   - **Source** `Sourced from a Project`
   - **Project** `site-automation`
   - **Inventory file** `inventories/site/hosts.yml`
   - Tick **Overwrite**, **Overwrite variables** and **Update on launch**.
3. Click **Create source**, then **Launch inventory update**. The rocket icon also starts it.

**You should see**, under **Groups**, `stigman`, `mariadb_hosts`, `patch_hosts`... Under
**Hosts** you should see your servers. Open a group: its **Variables** are the ones from
`group_vars/<group>.yml`.

## Step 6. The first job template: Health check

**What.** A template that runs `playbooks/health_check.yml`.

**Why.** A job template is the thing you launch. It fixes which playbook, which inventory and
which credentials. Its survey asks which checks to run.

1. **Automation Execution → Templates → Create template → Create job template**.
2. Fill in:

   | Field | Value | Why |
   |---|---|---|
   | Name | `Health check` | |
   | Job type | Run | (Check also works: the checks read the same way) |
   | Inventory | `Linux servers` | |
   | Project | `site-automation` | |
   | Playbook | `playbooks/health_check.yml` | |
   | Execution environment | Minimal execution environment | |
   | Credentials | `Linux ssh (sudo)` (+ `MariaDB monitor` if you made it) | how AAP logs in |
   | Limit | leave empty, tick **Prompt on launch** | so you can run it on one host |
   | Privilege escalation | ticked | the checks read root-only files |

3. Click **Create job template**.
4. **Survey** tab → **Create survey question**:
   - **Question** `Which checks?`
   - **Answer variable name** `health_checks`
   - **Answer type** *Multiple Choice (multiple select)*
   - **Choices**, one per line: `daily`, `weekly`, `all`, `disk`, `mounts`, `services`,
     `performance`, `time`, `network`, `logging`, `selinux`, `fapolicyd`, `auditd`,
     `accounts`, `certs`, `patching`, `mariadb`, `mysql`, `database`, `containers`, `stig`, `sso`
   - **Default answer** `daily`. Tick **Required**. Click **Create question**.

   **Made this survey with an earlier release?** AAP never updates a survey for you: open the
   **Health check** template → **Survey** tab → click the `health_checks` question → **Edit** →
   add `containers` and `sso` on new lines under **Choices** → **Save**. (`daily` and `all` already include
   the containers and sso checks without that; the choice is for running one on its own. `stig`, the STIG
   drift scan, is in no shortcut: add it the same way to run it by name.)
5. Turn the survey **on** (the switch at the top of the Survey tab).

**You should see** the template in the Templates list with a rocket icon.

## Step 7. Run it on one host and read the output

**What.** Launch the health check on a single server.

**Why.** Start small. You will see what the checks find on a real host, and whether the
thresholds suit you.

1. Click the rocket on **Health check**. **Limit**: one host name. Survey: `daily`.
   Click **Next**, then **Launch**.
2. The job output scrolls by. The parts to read:
   - `Check disk | run`, `Check services | run`...: each check running (green `ok` lines are
     normal).
   - **`Report | result for this host`**: the verdict in plain words. Either
     `HEALTHY. Checks run: ...` or a list of `[CRITICAL]` / `[WARNING]` findings. Each finding
     has a `look:` line: a command you can paste on the host to see more.
   - **`Report | summary of all hosts`**: one line for all hosts, for example `3 healthy, 1 with findings`.
   - A red **`FAIL this host because it has findings`** at the end. This is **on purpose**: a
     job with findings fails, so a workflow can react (open tickets). It does not mean the
     playbook broke.
3. The **Details** tab shows who launched it, when, and the exact revision of the repository.

**You should see** a finished job, green if the host is healthy, red with findings otherwise.

## Step 8. Tune the thresholds

**What.** Make the findings match what you care about.

**Why.** Defaults are a starting point. If a warning is expected on some host, change the
setting for that host or group, not the code.

1. Change the setting in the project's settings file `playbooks/group_vars/<group>.yml` (every
   host: `all.yml`; one host: `playbooks/host_vars/<host>.yml`, create it). This is the place
   [VARIABLES.md](VARIABLES.md) recommends, and it wins over the same setting in
   `inventories/site/group_vars/` or in an AAP group or inventory Variables box. The file name must
   be the exact group or host name. Examples:
   ```yaml
   check_disk_overrides:
     /var/log/audit: {warn: 70, crit: 85}      # this filesystem: warn earlier
   check_services_ignore_failed: ['^dnf-makecache']
   site_fail_on: [critical]                    # warnings are reported but do not fail the job
   ```
   (With `[critical]`, a check that could not run, `<check>:check-error`, still fails the host:
   a check that did not run is not a healthy result.)
2. Commit and push. `playbooks/group_vars/` is read straight from the project, which syncs on
   launch: nothing else to do. Only if you changed `inventories/site/group_vars/` instead, run the
   inventory source again in AAP (**Inventories → Linux servers → Sources → Launch inventory
   update**): those files reach AAP only through the inventory source.
3. Launch the health check again.

**You should see** the finding gone, or at its new threshold.

## Step 9. The other job templates

Create each the same way as step 6: **Inventory** `Linux servers`, **Project** `site-automation`,
**Execution environment** Minimal. For the ones that log in to hosts, tick **Privilege escalation**
and leave **Limit** empty with **Prompt on launch** ticked. Only the differences are listed. A
survey question is *Multiple Choice (single select)* unless it says otherwise.

> **Two templates run on the controller, not on hosts:** POA&M status and ServiceNow tickets. For
> these, do **not** tick Prompt on launch for Limit. A workflow's Limit (for example `patch_hosts`) is
> passed to every step that prompts for one. These playbooks run on `localhost`, so the Limit would
> match nothing and the step would silently do nothing, and still show green. **ServiceNow health**
> needs no `localhost` in a Limit (1.0.0: a host of the Limit stands in for it), but leave its Limit
> unprompted too: a workflow's Limit would leave its MID Server hosts and nodes unread.

### Troubleshoot

On demand, when someone reports a problem. Always launch it with a **Limit**: the host with the
problem. Findings do not fail this job.

| Field | Value |
|---|---|
| Playbook | `playbooks/troubleshoot.yml` |
| Credentials | `Linux ssh (sudo)` |
| Survey: `ts_area` | "What kind of problem?" Choices: `overview`, `disk`, `performance`, `service`, `network`, `selinux`, `fapolicyd`, `login`, `time`, `logs`, `mariadb`, `mysql`. Default `overview` |
| Survey: `ts_service` | *Text*, not required. "Service name (for area = service), e.g. nginx" |
| Survey: `ts_target` | *Text*, not required. "host:port it cannot reach (for area = network)" |
| Survey: `ts_since` | *Text*. "How far back to read logs". Default `-2h` |

### Database health - MariaDB / MySQL

The database check on its own, for **MariaDB and MySQL**, installed on the host or in **podman
containers** (one, several, found automatically, rootless). Give it to the database team. It only
reads: no data is read, nothing is changed. Set the databases up first
([MARIADB.md](MARIADB.md)): the container name in a settings file, and the account for the
credential.

| Field | Value |
|---|---|
| Name | `Database health - MariaDB / MySQL` |
| Playbook | `playbooks/database_health.yml` |
| Credentials | `Linux ssh (sudo)` and `MariaDB monitor` (the read-only database account) |
| Privilege escalation | ticked |
| Job type | Run, with **Prompt on launch** ticked, so you can pick *Check* first |
| Limit | empty, **Prompt on launch** ticked. The job runs on the groups `mariadb_hosts`, `mysql_hosts`, `database_hosts`, `mariadb` and `mysql`; a Limit narrows that to one host or group. A Limit cannot add a server outside those groups: for that, put `target: <group or host>` in the template's **Variables** |
| Survey | none. (Optional: a *Multiple Choice* `use_act`, choices `no` and `yes`, to add ACT's explanation; then also attach the *ACT model key* credential, [ADDING_ACT.md](ADDING_ACT.md)) |

Steps: create the template as in step 6, then launch it twice.

1. Launch with **Job type** `Check`. You should see, for every database host, a `MariaDB | status`
   line such as `MySQL 8.4.11 - container snow-mysql (podman, image ...): up 312.4 h, 23/151
   connections ...`, then `HEALTHY` (or a list of findings, each with a command to look further),
   and at the end `N healthy, M with findings`. *Check* is safe here: the job only reads either way.
2. Launch with **Job type** `Run`. The result is the same. A host with findings shows as failed, so
   a workflow can open a ticket ([workflow 8](WORKFLOWS_AND_SCHEDULES.md#8-database-watch-mariadb-and-mysql-hourly)).

If a host prints `mariadb:connect` with `Access denied`, the credential is missing, its password is
not the one this container has (each container has its own root password: the finding names every
container that refused it), or the account lacks a privilege: [MARIADB.md](MARIADB.md#4-the-login-the-mariadb-monitor-credential).

### Service watch

Two templates and a workflow: the steps are in [SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md)
(Parts 5 and 6). The one field to decide here is which hosts it watches.

| Field | Value |
|---|---|
| Playbooks | `playbooks/service_watch.yml` (*Service watch - check*) and `playbooks/service_fix_approved.yml` (*Service watch - apply approved fix*) |
| Credentials | `Linux ssh (sudo)`, plus `ACT model key` on the check template |
| Variables | optional: `target: <group or host>`. Without it the jobs run on the group `stigman` - a **group inside the template's inventory**, not an inventory called stigman (if there is no such group, the job stops and lists the groups the inventory has). To watch the containers of other servers, put that group (or `all`) here, on **both** templates. Which containers are watched on each host is found by itself: every container that should be running, root's and each user's ([SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md), "Which containers are watched") |
| Survey | on the workflow: `watch_mode` (`approval` / `self-heal`) |

### Certificate report

Weekly: one table of every certificate on every host, soonest expiry first.

| Field | Value |
|---|---|
| Playbook | `playbooks/cert_report.yml` |
| Credentials | `Linux ssh (sudo)` (+ `Keystore password` if you use it) |
| Survey: `check_certs_warn_days` | *Integer*. "Warn this many days before expiry". Default `30` |

### Trust store report

Weekly, and when a CA incident is announced: which trust stores still hold a compromised or dropped
certificate authority ([TRUST_STORES.md](TRUST_STORES.md)).

| Field | Value |
|---|---|
| Playbook | `playbooks/trust_report.yml` |
| Credentials | `Linux ssh (sudo)` |
| Variables | `check_trust_extra` for certificates of your own; `check_trust_severity` to change a severity; `check_trust_remove: true` to take the certificates out (run as Check first) |

### STIG drift report

Weekly, and after patching: each Linux host's OpenSCAP STIG scan against its checklist in STIG Manager
(read-only) and against its earlier scans; the scans stay on the hosts ([STIG_DRIFT.md](STIG_DRIFT.md)).

| Field | Value |
|---|---|
| Playbook | `playbooks/stig_drift_report.yml` |
| Credentials | `Linux ssh (sudo)`, `STIG Manager API` (the client: your autostig one, or another with `stig-manager:collection:read` and a grant in the collections); `Windows file share` when Evaluate-STIG's answer files are on a share (`check_stig_evaluate_answers`) |
| Variables | `aap/extra_vars/stig_drift_report.yml`: `check_stig_stigman_api`; each host's `check_stig_stigman_collection` in the inventory (per group or host) |

### Windows STIG drift report

Weekly, and after patching: Evaluate-STIG on each Windows server - every STIG that applies - each checklist against
the server's asset in STIG Manager (read-only) and against its earlier scans; the scans stay on the servers
([STIG_DRIFT.md](STIG_DRIFT.md#windows-servers)).

| Field | Value |
|---|---|
| Playbook | `playbooks/win_stig_drift_report.yml` |
| Credentials | `Machine (Windows)` (an administrator: Evaluate-STIG runs as SYSTEM in a one-time scheduled task), `STIG Manager API` (the same as the Linux report) |
| Variables | `aap/extra_vars/win_stig_drift_report.yml`: `check_stig_stigman_api`; `win_check_stig_evaluate` if Evaluate-STIG is not found; each server's `check_stig_stigman_collection` in the inventory |

### STIG recheck

After fixing hosts, or before updating STIG Manager: the rules STIG Manager has Open or Not Reviewed for each host
checked again on it - only those - and what to update in STIG Manager (read-only); report only
([STIG_DRIFT.md](STIG_DRIFT.md#the-stig-recheck)). Two templates, as for the drift report.

| Field | Value |
|---|---|
| Playbook | `playbooks/stig_recheck.yml` (Linux), `playbooks/win_stig_recheck.yml` (Windows) |
| Credentials | as the STIG drift report and the Windows STIG drift report: the machine credential and `STIG Manager API` (Linux: and `Windows file share` with `check_stig_evaluate_answers` on a share) |
| Variables | `aap/extra_vars/stig_recheck.yml`, `win_stig_recheck.yml`: `check_stig_stigman_api` (required: what to recheck is read from it); the scanner settings of the drift report |

For workflow 37, make a copy of each, *STIG recheck - check* (and *Windows STIG recheck - check*), with
`check_stig_update_workflow: true` in its Variables.

### STIG Manager - update

Workflow 37's (and 40's) step after the approval: it writes the reviews the STIG recheck's (or the checklist import's)
check listed to STIG Manager, each only if it is unchanged since the check - and, with `check_stig_update_create_assets`, creates the new assets it listed (its
client then needs Manage) - and nothing else ([STIG_DRIFT.md](STIG_DRIFT.md#updating-stig-manager-with-an-approval)).

| Field | Value |
|---|---|
| Playbook | `playbooks/stigman_update.yml` |
| Inventory | any (it runs on the controller) |
| Credentials | a second `STIG Manager API` credential: the client that may write reviews (scope `stig-manager:collection`, a grant in the collections). The reports keep their read-only one |
| Variables | `aap/extra_vars/stigman_update.yml`: none needed when `check_stig_stigman_api` is in `all.yml`. Tick **Prompt on launch** for Job type, for a dry run |

### STIG Manager - import checklists

Workflow 40's check: the checklists (CKL, CKLB) on your share - VMware's InSpec ones too - matched to STIG Manager's
assets (by the host name) and installed STIGs (by their rules); the reviews to write and the new assets, for the
approval. Reads only ([CKL_IMPORT.md](CKL_IMPORT.md)).

| Field | Value |
|---|---|
| Playbook | `playbooks/stigman_ckl_import.yml` |
| Inventory | any (it runs on the controller) |
| Credentials | `STIG Manager API` (the read-only one; Full in the collection) and `Windows file share` (Read on the folder) |
| Variables | `aap/extra_vars/stigman_ckl_import.yml`: `stigman_ckl_import_src`, `stigman_ckl_import_collection` |
| Survey (optional, 1.58.0) | `What should this run do?` - variable `stigman_ckl_import_mode`, Multiple Choice (single select): `import`, `import and scorecard`, `scorecard`. Default `import` |
| Credentials for the scorecard (optional) | `Red Hat Ansible Automation Platform` (last week's numbers from AAP's job history) and `Report database` (a longer history) |

For workflow 40, make a copy, *STIG Manager - import checklists - check*, with `stigman_ckl_import_workflow: true` in its
Variables.

The STIG compliance scorecard (1.58.0) is the survey choice `import and scorecard` or `scorecard`: the open findings
per collection, the week's change and the top rules, first in this job's report. It reads STIG Manager only.
[CKL_IMPORT.md](CKL_IMPORT.md#the-stig-compliance-scorecard-1580).

As STIG Manager Watcher (0.76.0: on a schedule, written at once, several collections, the files moved - `stigman_ckl_import_auto`,
`stigman_ckl_import_collections`, `stigman_ckl_import_move`): the *STIG Manager API* credential is the client that writes
(Full in every collection searched, Manage in the staging one), the *Windows file share* account needs **Modify** on the
folder. [CKL_IMPORT.md](CKL_IMPORT.md#switching-over-from-stig-manager-watcher).

### Network performance report

Hourly or daily, and when users say "the network is slow": latency, loss and jitter from each Linux host to
its targets, its OCSP responders, its interfaces' drops, against its own usual ([NETWORK_PERF.md](NETWORK_PERF.md)).

| Field | Value |
|---|---|
| Playbook | `playbooks/net_perf_report.yml` |
| Credentials | `Linux ssh (sudo)` |
| Variables | `aap/extra_vars/net_perf_report.yml`: `net_perf_targets` (and `net_perf_ocsp`, `net_perf_iperf_pairs`); `target:` the group to measure from |

### VMware - trust store report

vCenter's trusted root store and each ESXi host's trusted CAs, against the same list, on its own.

| Field | Value |
|---|---|
| Playbook | `playbooks/vmware_trust_report.yml` |
| Credentials | `VMware vCenter` |
| Variables | `aap/extra_vars/vmware_trust_report.yml`: `vmware_trust_esxi: false` for vCenter only; `check_trust_remove: true` to delete (run as Check first) |

### Windows - trust store report

The Windows servers' certificate stores, Java and Python, against the same list (the Windows health
check's weekly set runs the check `trust` too).

| Field | Value |
|---|---|
| Playbook | `playbooks/win_trust_report.yml` |
| Credentials | `Machine (Windows)` |
| Variables | `aap/extra_vars/win_trust_report.yml`; `check_trust_remove: true` to put the certificates in Disallowed and delete them (run as Check first) |

### Certificate renewal - CSRs

A new key and a CSR on the host for each certificate that expires (in a file, on a port, in a keystore),
with the CSR attached to the certificate's ServiceNow incident (step 3 of workflow 7;
[RUNBOOKS.md](RUNBOOKS.md), "Certificate renewal"). It sends no email.

| Field | Value |
|---|---|
| Playbook | `playbooks/cert_renew_csr.yml` |
| Credentials | `Linux ssh (sudo)`, `ServiceNow API` (+ `Keystore password` if the certificate report uses it) |
| Variables | `servicenow_assignment_group: <your PKI or Linux team>`: who gets a ticket this job opens (a certificate with no ticket yet). `cert_skip_hosts: [<your Satellite and Capsules>]` if they are not in a group `sat` (left out of the report too). `cert_renew_skip_hosts: [<IdM, AAP ...>]` for servers renewed by hand: reported, never a CSR. `cert_renew_self_signed: true` for CSRs for self-signed certificates too (never postfix's placeholder). `cert_renew_attach_ext: txt` when your instance refuses `.csr` attachments (a refused one is tried as `.txt` anyway). Better in `all.yml`, so the certificate report gets the same |
| Job type | try it as **Check** first: it makes and sends nothing |

**Windows:** *Windows certificate renewal - CSRs* (`playbooks/win_cert_renew_csr.yml`) does the same on
Windows servers with `certreq`, with the Windows machine credential: [WINDOWS.md](WINDOWS.md#windows-certificate-renewal---csrs).

### Certificate install - check / approved, and the restore

When CSRs are ordered from the PKI's catalog item, issued certificates are installed after an approval:

1. Create **Certificate install - check** (`playbooks/cert_install_check.yml`) with credentials `Linux ssh (sudo)` and `ServiceNow API`.
2. Put it in a workflow with an **Approval** step (**Run on fail**).
3. Create **Certificate install - approved** (`playbooks/cert_install_approved.yml`) with the same credentials and inventory, **no** Limit, and **no** Prompt on launch for Variables.
4. Create **Certificate restore** (`playbooks/cert_restore.yml`) to roll back an installed certificate.
5. **Windows:** create the same three templates with `playbooks/win_cert_install_check.yml`, `playbooks/win_cert_install_approved.yml` and `playbooks/win_cert_restore.yml`, using the Windows machine credential.
6. **vCenter and ESXi:** create **VMware - certificate request** (`playbooks/vmware_cert_request.yml`, on demand) and **VMware - certificate install - check / approved** (`playbooks/vmware_cert_install_check.yml`, `vmware_cert_install_approved.yml`; credentials: `VMware vCenter`, `ServiceNow API`), workflow 39 ([VMWARE.md](VMWARE.md#installing-the-issued-certificates-of-vcenter-and-the-esxi-hosts-with-an-approval)).
   ESXi 8.0 U3 hosts that need CN = FQDN + SAN (FQDN, short name, IP): the three **ESXi ... over SSH** templates and the workflow
   *ESXi certificate install over SSH, with an approval* instead - **AAP - set up job templates** makes them; they need a **Machine**
   credential with the ESXi local administrator (root) besides **VMware vCenter** ([VMWARE.md](VMWARE.md#esxi-certificates-over-ssh-the-csr-on-the-host-the-install-after-an-approval)).
7. **PKI sends only `.cer`:** keep the DoD PKI CA bundle at `playbooks/files/dod_pki_bundle.p7b` and set `cert_install_ca_bundle: files/dod_pki_bundle.p7b` in `all.yml`. Run **PKI - DoD bundle check** (`playbooks/pki_bundle_check.yml`, no credential, weekly) to email newer bundles. Details: [CERT_INSTALL.md](CERT_INSTALL.md).

### Network device certificate report / renewal

The certificates of switches, firewalls, printers, iLO / iDRAC ... read from the controller: no login to the
devices. Both run on the controller (Limit empty, **no** Prompt on launch). Report: `playbooks/net_cert_report.yml`,
no credential. Renewal: `playbooks/net_cert_renew.yml`, `ServiceNow API` (and a Machine credential for the Cisco
devices with `net_cert_cisco_csr`). The devices, the templates and the settings: [NETWORK_CERTS.md](NETWORK_CERTS.md).

### Network config backup / load

Cisco IOS / IOS-XE (its CLI: a Machine credential that logs in to the devices) and Palo Alto PAN-OS (its XML
API from the controller: the `Palo Alto PAN-OS API` credential). Backup: `playbooks/net_config_backup.yml`, with
the `Network config git repository` credential and `net_config_git_repo` - a **private, internal** repository:
the configurations hold the devices' secrets (or `net_config_store: share`). Load: `playbooks/net_config_load.yml`,
with `ServiceNow API` - it needs a change request in Implement (`net_config_change`); run it in Check first. The
devices, the templates and the settings: [NETWORK_CONFIG.md](NETWORK_CONFIG.md).

### Certificate inventory (CSV / SQL Server)

Not a template: a setting of every certificate report (`cert_inventory_files`, `cert_inventory_sql`). For the
SQL Server table, add the *SQL Server (certificate inventory)* credential to each report template:
[CERT_INVENTORY.md](CERT_INVENTORY.md).

### POA&M status

Weekly. Runs on the controller and reads `poam/poam.csv` from the project.

| Field | Value |
|---|---|
| Playbook | `playbooks/poam_status.yml` |
| Credentials | none (+ `STIG Manager API` for the cross-check) |
| Privilege escalation | not needed |
| Limit | empty, and **no** Prompt on launch (it runs on the controller) |
| Survey: `poam_stigman_api` | *Text*, not required. "STIG Manager API URL (blank = skip the cross-check)" |

### ServiceNow - test ticket

Run once before the tickets step, and again after a password or certificate change. It opens a
test incident, reads it back, adds a work note and resolves it, with PASS / WARN / FAIL for each
step ([SERVICENOW_SETUP.md](SERVICENOW_SETUP.md)). Runs on the controller.

| Field | Value |
|---|---|
| Playbook | `playbooks/servicenow_test_ticket.yml` |
| Credentials | `ServiceNow API` |
| Job type | Run, with **Prompt on launch** ticked, so you can pick *Check* (a dry run: it only logs in and reads) |
| Privilege escalation | not needed |
| Limit | empty, and **no** Prompt on launch (it runs on the controller) |
| Survey | none |

### ServiceNow - catalog test

Only with `cert_renew_servicenow: catalog` (the certificate renewals order the PKI's catalog item instead of
opening incidents). It finds `cert_renew_catalog_item`, lists its questions by their internal names and checks
`cert_renew_catalog_variables` against them, PASS / FAIL per step; `servicenow_catalog_test_order: true` also
orders it once with a test CSR ([CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md)). Runs on the controller.

| Field | Value |
|---|---|
| Playbook | `playbooks/servicenow_catalog_test.yml` |
| Credentials | `ServiceNow API` (the account that will order) |
| Variables | `cert_renew_catalog_item: <the item's name or sys_id>` - the rest: [aap/extra_vars/servicenow_catalog_test.yml](../aap/extra_vars/servicenow_catalog_test.yml) |
| Limit | empty, and **no** Prompt on launch (it runs on the controller) |
| Survey | none |

### ServiceNow tickets

Only useful as a workflow step after a check. Runs on the controller.

| Field | Value |
|---|---|
| Playbook | `playbooks/servicenow_tickets.yml` |
| Credentials | `ServiceNow API` |
| Privilege escalation | not needed |
| Limit | empty, and **no** Prompt on launch (it runs on the controller) |
| Survey | none |

### ServiceNow health

Hourly. The instance's view runs on the controller; the MID Server hosts are read over WinRM
([SERVICENOW_SETUP.md](SERVICENOW_SETUP.md#mid-servers)).

| Field | Value |
|---|---|
| Playbook | `playbooks/servicenow_health.yml` |
| Inventory | your **Windows** inventory, with the MID Server hosts in a group `servicenow_mid_hosts` (without that group: any inventory, the instance's view only) |
| Credentials | `ServiceNow API`, and the Windows inventory's `Machine (Windows)` credential |
| Privilege escalation | not needed |
| Limit | empty, and **no** Prompt on launch (it runs on the controller) |
| Survey | none |
| Variables | `servicenow_health_part: mids` when a second template reads a self-hosted instance's nodes (below) |

### ServiceNow health - nodes

Only for a self-hosted instance: its front-end nodes, its database host and the cluster, hourly, in the
same report as the MID Servers' template's ([SERVICENOW_SETUP.md](SERVICENOW_SETUP.md#self-hosted-instance)).

| Field | Value |
|---|---|
| Playbook | `playbooks/servicenow_health.yml` |
| Inventory | your **Linux** inventory, with the groups `servicenow_nodes` and `servicenow_db_hosts` (no `servicenow_nodes` group: the nodes in the Limit) |
| Credentials | `ServiceNow API`, `Linux ssh (sudo)`, `MariaDB monitor` |
| Privilege escalation | ticked |
| Limit | empty (one node: its name - nothing else is contacted; with no `servicenow_nodes` group: the nodes, `node01,node03`) |
| Variables | `servicenow_health_part: nodes` |
| Survey | none |

### Patch hosts

Monthly, inside the *Patch with checks* workflow. Run it as *Check* first: it lists what would be
updated and changes nothing.

| Field | Value |
|---|---|
| Playbook | `playbooks/patch_hosts.yml` |
| Credentials | `Linux ssh (sudo)`; and a **VMware vCenter** credential with `patch_snapshot: true` (a snapshot of each VM before it is patched: [RUNBOOKS.md](RUNBOOKS.md#snapshot-before-patching)) |
| Job type | Run, with **Prompt on launch** ticked, so you can pick *Check* (a dry run) |
| Variables | **required**: `target: <group>`, the name of a **group (or host) inside the inventory** - not the inventory's own name. For example `target: stigman`, or `target: all` when the template's inventory holds only the servers to patch. Without it the job looks for a group called `patch_hosts`, and stops with a message that lists the groups your inventory does have |
| Survey: `patch_security_only` | "Security updates only?" Choices `false`, `true`. Default `false` |
| Survey: `automatic_restarts` | "Reboot hosts automatically when the updates need it?" Choices `no`, `yes`. Default `no` (no automatic restarts: the job lists the hosts that need a reboot). Leave this question out when `all.yml` has `patch_reboot_allowed: false` (1.74.1): then the job never reboots a host |
| Survey: `patch_serial` (optional) | "How many hosts at a time?" *Integer*, minimum 1. Default `1`. Only here or in Variables: in `all.yml` it does nothing |
| Survey: `patch_snapshot` (optional) | "VMware snapshot of each VM before it is patched?" Choices `false`, `true`. Needs the VMware vCenter credential |

### Apply approved ACT fix

Only inside the approval workflow ([ADDING_ACT.md](ADDING_ACT.md)). Create it when you add ACT.

| Field | Value |
|---|---|
| Playbook | `playbooks/act_fix_approved.yml` |
| Credentials | `Linux ssh (sudo)` (no ACT key: it runs the approved commands itself) |
| Job type | Run, with **Prompt on launch** ticked, so a workflow can run it as *Check* (a dry run that only shows what it would run) |
| Variables | leave **Prompt on launch** unticked |
| Survey | none |

### VMware jobs and reports

They run against vCenter, not your hosts, and have their own setup: the VMware execution
environment, a vCenter credential, one template per job. Follow [VMWARE.md](VMWARE.md); the
emails are in [EMAIL_REPORTS.md](EMAIL_REPORTS.md). The VM deploy from a ServiceNow ticket has a guide
of its own, setup included: [VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md).

### VMware pick lists (choose what to restart, which snapshots to delete)

Three templates - `VM - refresh the pick lists` (`playbooks/vm_pick_refresh.yml`, scheduled every 30
minutes, with the **VMware vCenter** and the **Red Hat Ansible Automation Platform** credentials),
`VM - delete picked snapshots` and `VM - restart picked VMs` - and two workflows (plan, approval, the
same template again) whose survey has the multiple-select question the refresh fills. The AAP
credential's user needs the **Admin** role on those workflows. Click by click: [VMWARE.md](VMWARE.md),
"Pick lists"; the workflows: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md), 26 and 27.

### AAP - report email question ("Also email the report to")

One template - `AAP - report email question` (`playbooks/aap_email_question.yml`), with only the **Red Hat
Ansible Automation Platform** credential (its user: **Admin** on the report templates and their workflows),
any inventory, no Limit. Run it with **Check** first, then for real, once all your report templates exist (and
again when you add one): it adds the optional box **Also email the report to** to every report template's
survey and to the workflows that run them. What it does and what people can type:
[EMAIL_REPORTS.md](EMAIL_REPORTS.md), "Also email the report to".

### AAP - set up Event-Driven Ansible

Optional on AAP 2.7 with EDA installed. Keep the VM pickup schedule and disable
Concurrent jobs on the pickup. Sync Git and run **AAP - set up job templates**
to add the pickup survey and this setup job (`playbooks/aap_eda_setup.yml`).
Attach the Red Hat Ansible Automation Platform credential with Controller read
and EDA setup access. Set the organization, mirrored DE image and existing EDA
credential names in `aap/extra_vars/aap_eda_setup.yml`. Check first, then Run.
Verify the disabled activation and use the printed event stream URL in the
[ServiceNow webhook setup](VM_DEPLOY_GUIDE.md#12-optional-start-the-pickup-from-a-servicenow-webhook-eda).

### AAP - set execution environment

One template - `AAP - set execution environment` (`playbooks/aap_ee.yml`), with only the **Red Hat Ansible
Automation Platform** credential (its user: **Admin** on the job templates, and **Use** on the execution
environment), any inventory, no Limit. It puts one execution environment on many job templates at once, after
you add a new one to AAP - instead of editing each template. In its Variables (`aap/extra_vars/aap_ee.yml`):

- `aap_ee_name`: the execution environment, as AAP names it (*Automation Execution > Infrastructure >
  Execution Environments*), or its ID when two have that name;
- which templates, at least one of: `aap_ee_project` (your site-automation project's name: its templates),
  `aap_ee_from` (only those on these EEs now, e.g. `[Minimal execution environment]`), `aap_ee_templates`
  (by name or ID); `aap_ee_exclude` leaves some out - jobs that need another EE, such as the network config
  jobs for Palo Alto when your all-in-one EE has no Palo Alto.

Launch it with Job type **Check** first: it lists every template it would change, from which EE to which, and
the EE's image - nothing is changed. Then for real. A template with no EE set uses the project's or
organization's default: it is listed and left as it is, unless `aap_ee_from` has `none`. A name that matches
nothing - a misspelled exclude, say - or two templates changes nothing at all: the job lists what it would change,
and fails.

**A rebuild:** build and push the EE with the next tag (`PUSH=hub.example.mil bash build-ee.sh all-in-one 3`), then
run this job with `aap_ee_name` and `aap_ee_image` (the new image, `hub.example.mil/site-ee-all:3`) - Check first:
it changes that EE's **Image**, and every template already on it runs the new image; no template need be picked
(add `aap_ee_project` to move the others onto it in the same run). The image it has now is refused: an execution
node that has pulled a tag keeps it, so a rebuild pushed under the same tag would never reach the jobs. Its user
needs **Admin** on the execution environment for this. (By hand: change the EE's **Image** in AAP.)

### Create the job templates from the catalog

One template - `AAP - set up job templates` (`playbooks/aap_templates_setup.yml`), with only the **Red Hat Ansible
Automation Platform** credential (its user: **Admin** on the organization), any inventory, no Limit. It makes the job
templates of `aap/job_templates.yml` - one for each row of [JOB_TEMPLATES.md](JOB_TEMPLATES.md) - instead of by hand,
and checks the ones already there. It never deletes a template.

1. Make this one template by hand. Copy `aap/extra_vars/aap_templates_setup.yml` into its Variables box.
2. Fill in your inventory and credentials, and sync the project in AAP first (a missing playbook stops the job before it writes):
   - **2a. Default inventory:** set `aap_templates_inventory` to the inventory new templates get. Set `aap_templates_inventory_organization` if that inventory belongs to another organization (defaults to `aap_templates_organization`).
   - **2b. Credentials (`aap_templates_credentials`):** map each kind to your AAP credential name (examples below). Templates needing an unmapped kind are skipped with the kind name shown.
   - **2c. Separate Windows inventory (optional):** set `aap_templates_inventory_windows` to its AAP name (and `aap_templates_inventory_windows_organization` if in another organization). Check lists current and proposed inventories for existing Windows templates (`playbooks/win_*.yml` or `machine_windows`); Run applies the change and uses it for new Windows templates.

| Credential kind | Your credential |
|---|---|
| `machine` | Linux machine credential (SSH + sudo) |
| `stigman_api` | STIG Manager API credential |
| `ontap_write` | NetApp ONTAP credential that may grow volumes (*NetApp - expand a volume*) |
| `solarwinds_manage` | `SolarWinds (manage nodes)` credential (`aap/credential_types/solarwinds_manage.yml`, for *Windows - schedule a restart*) |
3. Optional: `aap_templates_ee` (an execution environment for `all`, `windows`, `network`), `aap_templates_only`
   (some templates, `*` and `?`), `aap_templates_label_portal: portal-actions` (the site portal's labels). With it, a
   `portal-area:` label of an area the catalog used before one section per platform (Reports, Disk & services,
   fapolicyd, Tickets ...) that is not the template's area now is listed as *stale portal-area label X on <template> -
   remove it by hand*. The job never takes a label off (another job or a person may have put it there).
4. Launch it with Job type **Check**. It lists each template:
   - *WOULD CREATE* - with its playbook, project, credentials, prompts and execution environment;
   - *DIFFERS* - field by field, *has X, should be Y* (the playbook, the project, a credential by kind, the prompts
     for Limit, Variables, Inventory and Job type, the execution environment: a kind you did not map is the
     project's). A workflow step's fixed settings too, such as `variable check_stig_update_plan_var: has none,
     should be stigman_update_plan_windows`. Bringing it right sets only those settings. Your own lines in its
     Variables are kept;
   - *already right*;
   - *same playbook, other name* - a template of yours runs that playbook: it is not made twice. For a workflow
     of yours that names the catalog's template, `aap_templates_create_alias: true` makes it under that name too
     (the site portal's own templates are the next item's);
   - *SKIPPED* - a credential kind not named, or the name used in another organization;
   - *left to another job* - the site portal's own templates. *NOT IN AAP* means it is missing: run
     **AAP - set up portal actions** ([SITE_PORTAL.md](SITE_PORTAL.md#setting-it-up-in-aap)), which makes it
     with the workflow that runs it. When the portal action runs that one template and a template of yours runs
     its playbook, the job also prints a line to copy instead: `portal_aap_names: {disk_space_request: 'Your name'}`.
   Two templates of one name in the organization stop the job before it writes anything: rename one.
5. Launch it again with Job type **Run**. It makes the missing templates. A template that differs is left as it is;
   set `aap_templates_overwrite: true` to bring it right. If a write fails, the job stops there and lists what it did
   before it, down to each credential attached.

**The workflows.** The same job makes 40 workflows from
[WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#the-job-makes-them-11070), after their templates,
including the STIG jobs ([STIG_JOBS.md](STIG_JOBS.md)):
- every node and link, as the chapter draws it: each check, gate, approval (name, timeout, description) and step;
- each node's answers (`health_checks = daily`, the gate's `workflow_gate_var` - in the STIG jobs `stigman_update_plan`,
  and `stigman_update_plan_windows` for the Windows check); Prompt on launch for **Limit**; the workflow's Variables
  (`mail_relay_action`);
- the templates its steps need: a dry run before an approval is a template of its own with Job type **Check** on the
  template (*Patch hosts (dry run)* ...), and *Service watch - check (approval only)*;
- its survey, when the job makes it; on a workflow already there (made by this job), a missing question is added, never required (1.159.3) - a question there is never changed or taken off, a survey switched off stays off;
- the site portal's label on the two STIG jobs, never on a step.

A step's answers come from its template's survey: *Health check*, *Troubleshoot* and *Windows health check* need the
questions their sections name (`health_checks`, `ts_area`, `use_act`, `site_act_level`). The job adds the missing ones and turns the
survey on - never one changed or taken off (Check:
*would add survey question(s)*). A step without the fixed Variables its node relies on is *SKIPPED*, said. The site portal's own workflows (40, 44 to 51) are left to *AAP -
set up portal actions*. A workflow of yours that has the same steps under another name is not made twice (*same steps,
other name*): rename it to the catalog's name (`aap_templates_rename_map`), or set `aap_templates_create_alias: true`.
A workflow of yours under the catalog's name is *NOT MADE BY THIS JOB*: each field and node that differs is listed,
and only `aap_templates_overwrite: true` takes it over. Schedules, approvers and notifications stay yours to add.

On Run, **AAP - set up job templates** saves each managed workflow's fingerprint under
`<organization ID>/workflow/<name>` in the AAP job artifact `aap_setup_fingerprints`. Both setup jobs keep entries
for other organizations and objects outside the current run. They search this template's successful Run jobs from
newest to oldest until they find a map or reach the end. Check publishes no map. The lookup uses the setup
credential's TLS verification and the role's CA even when `report_history: false`.

A matching fingerprint lets setup update the catalog fields and nodes. A difference is reported as *CHANGED BY HAND*.
An existing object without an ownership record for its organization is reported as *NOT MADE BY THIS JOB*, even
if its fields match. This also applies to old map keys without an organization. Set `aap_templates_overwrite: true`
to take over the selected workflow. When there is no saved map, a matching legacy marker can prove ownership.
Check previews removal of the marker and Run removes it, preserving the description's original whitespace.

If a history page or job detail cannot be read, the job reports all objects as unverified and stops before changing
AAP. It retries the failed read to recover the previous map. A Run republishes that map unchanged if recovered.
If the map remains unreadable, the last successful artifact stays authoritative.

A Check run lists each node of each workflow. It also names an old template or workflow it finds: *replaced by ...,
delete it when ready*, or *rename ... when ready* (your *STIG answer keys*). It never deletes or renames one.
When what replaces it is not in AAP and would not be made (it was skipped), it says *KEEP* instead: keep the old one.

Your own update and gate are used: a template that runs `playbooks/stigman_update.yml` or `playbooks/workflow_gate.yml`
under another name is that step (*uses 'STIG update' (playbooks/stigman_update.yml) for the update step*). Several:
name one in `aap_templates_step_names`. None: the job makes it, with `stigman_api_writer` (the client that may write
reviews) from `aap_templates_credentials`. A workflow whose step could not be found or made is skipped, said.

What it never changes: a template's schedules and survey, its Variables once it is made, and a credential of a type
the catalog does not name (a Teams webhook you added stays). A template takes one credential of a type: an optional
one of a type it already has (your Windows Machine credential beside the Linux one) is left off, and said. A new
template gets its Variables file with every setting switched off - switch on what you need.

### Describe the templates

Every job template and workflow of the project can carry a short description in AAP (1.79.11): what it does, what it
runs on, what it makes, what it reads and writes, and who to ask. Before you turn a job off, its description says what
it is for. The same job writes them: **AAP - set up job templates** with `aap_templates_describe: true`.

```
** Does: Runs read-only Linux checks (disk, services, time, SELinux, accounts ...) and fails hosts with findings ...
** Targets: Linux hosts of target (default all) within the Limit, over SSH with sudo (Machine credential) ...
** Produces: Findings per host in the job output, the report email and website page when set ...
** Supports: Run constraint=Read-only on target hosts (...); writes report email/website
** Contact: Owner=<your team>, Developer=<who changes it>
```

1. Set `aap_templates_description_owner` and `aap_templates_description_contact` in `playbooks/group_vars/all.yml` (one place, read by **AAP - set up job templates**, **AAP - set up portal actions** and **AAP - add workflow gates** so portal-managed templates and workflows get the Contact line too), or in the template's Variables (`aap/extra_vars/aap_templates_setup.yml`):

   ```yaml
   aap_templates_describe: true
   aap_templates_describe_only: true              # only the descriptions: no template made, checked or labelled
   aap_templates_description_owner: "SITEA operations team"    # Contact line; leave both empty for no Contact line
   aap_templates_description_contact: "SITEA automation team, automation@corp.example.mil"
   ```

2. Launch it with Job type **Check**. It lists every template and workflow of the project, with the old and the new
   first line:
   - *WOULD DESCRIBE* - an empty description or the exact “Made by AAP - set up job templates” placeholder;
   - *KEPT (hand-written)* - a description someone wrote: left as it is. `aap_templates_describe_overwrite: true`
     writes over it too;
   - *left to its own job* - a portal setup template or workflow, a catalog workflow this job made (1.107.0: in a
     describe-only run, every catalog workflow - a workflow of yours under that name is described by the full job), or an
     object carrying an old setup marker. Its setup job owns the description, including the Contact line, even during a
     describe-only run;
   - *no description known* - a template whose playbook is not in the catalog, or a workflow the catalog does not
     know: left as it is;
   - *not in AAP* - a catalog template or workflow your AAP does not have: counted in *in short* only.
     `aap_templates_describe_list_missing: true` lists each one (1.79.11d).
   *In short* also says when two of your templates run the same catalog template, e.g. `2 templates run
   playbooks/stigman_update.yml: 'STIG Manager - update', 'STIG Manager update' - keep one`. Both are described.
   When their Variables differ, it says so instead of *keep one*: they may be two different jobs.
   None of these fails the job. Only a description AAP refuses to save turns it red, and the others are still written.
3. Launch it again with Job type **Run**. Changes to an existing five-line description require
   `aap_templates_describe_overwrite: true` when this pass cannot verify who wrote it.

How it finds them:

- **A job template by its playbook** in the project, whatever you named it. Every template of that playbook gets
  the description. For a playbook with two catalog templates (*ServiceNow health* and *ServiceNow health - nodes*),
  the name decides first, then the template's Variables.
- **A workflow by its name**, else by the playbooks of its steps (the workflow gate aside). Your own service watch
  workflow is found by its steps, under any name. Two catalog workflows with the same steps (*Patch with checks*,
  *Patch with a dry run first*) are found by name only.
- **ACT's own playbooks** (`vendor/act/ansible/playbooks/`: podman health, triage, apply approved, fapolicyd denials)
  are described by their playbook too, when a template of yours runs one (1.79.11d). They are never made, and never
  *not in AAP*.
- The descriptions are in `aap/job_descriptions.yml`. The Owner and Developer come only from your settings, never from
  the repository.

The site portal shows the *Does* line on each card, and the other lines in its **Details** panel.

**AAP - set up job templates and AAP - set up portal actions in one go:** with `aap_templates_describe: true` and
`aap_templates_describe_only: false`, the job first makes or checks the templates, then describes them - a template it
made in this run gets its description in the same run. A list AAP did not give (AAP not reached) is a warning: nothing
is written for it, and the job stays green.

### Rename and match your templates

Your job templates and workflows can take the catalog's names (1.79.19), so they read like these guides and the site
portal's cards. The same job can also bring some of their fields to the catalog's. It is **AAP - set up job
templates** again, with three settings. It never deletes anything.

1. In the template's Variables (`aap/extra_vars/aap_templates_setup.yml`):

   ```yaml
   aap_templates_rename: true
   aap_templates_create_missing: false     # rename and match only: no catalog template you lack is made
   aap_templates_match: [inventory, credentials, prompts, ee, labels]    # or fewer; [] = none
   aap_templates_rename_map: {}            # e.g. {"Our container watch": "Service watch - approve or self-heal"}
   ```

2. Launch it with Job type **Check**. Nothing is written. It lists:
   - *WOULD RENAME* - `job 'Daily health check' -> 'Health check' - by the playbook`;
   - *NOT RENAMED (name taken)* - AAP has that name already (a job template or a workflow, in any organization).
     Rename or remove that one first;
   - *NOT RENAMED (one of several)* - two of your templates run one catalog template. *In short* names them:
     `2 job templates run playbooks/stigman_update.yml: 'STIG Manager - update', 'STIG Manager update' - 'STIG
     Manager - update' has the catalog's name; the other left`. With neither named right, it says *name one in
     aap_templates_rename_map*;
   - *not renamed* - with the reason: an area left out, a template another job makes, or one a site portal action
     runs (see below);
   - *WOULD FIX* - the fields `aap_templates_match` brings right, each as *has X, should be Y*. Other fields that
     differ are named on the next line.
   *In short* counts what is already right.
3. Launch it again with Job type **Run**. The names change, then the fields. A rename AAP refuses turns the job red
   and is named. The other renames are still done.
4. Run it again: everything is *already right*, and nothing is written.

How it finds them - the way the descriptions do:

- **A job template by its playbook** in the project. For a playbook with two catalog templates (*ServiceNow health*
  and *ServiceNow health - nodes*), the name decides first, then the template's Variables.
- **A workflow by its name**, else by the playbooks of its steps. One that fits two catalog workflows is not renamed,
  nor one with another kind of step (a workflow inside it, a project or inventory update).
- **`aap_templates_rename_map`** goes first: `{"Your name": "New name"}`. It names any template or workflow of the
  organization, also one the catalog does not know. It also picks the one to rename when you have several of one
  catalog template.

What is never renamed unless the map names it (a name the map gives stays: the next run does not rename it again):

- **The areas in `aap_templates_rename_skip_areas`** (default `[Network]`: the networking templates - every one that
  runs on the Network execution environment). The match leaves them out too. A template's area here is its catalog area
  now or the one it had before one section per platform (`skip_areas` in the catalog), so `[Reports]` still works.
- **The templates and workflows AAP - set up portal actions makes** (*STIG recheck*, *Disk - clean up (approved)* ...):
  that job knows its own by name. Nothing is renamed onto those names either.
- **One a site portal action runs** - named in `portal_aap_names`, `portal_actions_extra` or `portal_actions`. The site
  portal looks it up by that name when it starts. When the map renames it, the job prints the line to change, e.g.
  `portal_aap_names: disk_space_request - change 'Patch' to 'Patch hosts'`. Change it in your settings, then run
  **Site portal - deploy**.

What `aap_templates_match` brings right, on your templates that the catalog knows:

| Word | What changes |
| --- | --- |
| `inventory` | the inventory, to `aap_templates_inventory` |
| `credentials` | the kinds the catalog needs and the template lacks are added. Nothing is taken off: a template takes one credential of a type, so a Machine credential of yours stays, and that is said |
| `prompts` | Prompt on launch for Limit, Variables, Inventory and Job type |
| `ee` | the execution environment, from `aap_templates_ee` |
| `labels` | the site portal's labels (`portal` and `portal-area:<area>`) |

A rename changes only the name. The template's id, description, Variables, survey, schedules and credentials stay. With
`aap_templates_describe: true`, the descriptions are written in the same run, under the new names.

### Move templates to another inventory

One template - `AAP - move templates to another inventory` (`playbooks/aap_inventory_move.yml`), with only the **Red
Hat Ansible Automation Platform** credential (its user: **Admin** on the organization), any inventory, no Limit. It
moves every job template, workflow, workflow node and schedule of the organization from one inventory to another -
for example from `rhel-hosts-old` to `linux-hosts-idm`. It changes only the inventory: never a Limit, Variables,
credential or anything else.

1. Make this one template by hand. Copy `aap/extra_vars/aap_inventory_move.yml` into its Variables box.
2. Name the move, with the inventories' exact names:

   ```yaml
   aap_inventory_replace:
     - {from: "rhel-hosts-old", to: "linux-hosts-idm"}
   ```

   Both are looked up in `aap_inventory_replace_organization` (`Default` unless you set it), the organization whose
   templates and workflows move. An inventory of another organization: name it in the entry, with the credential's user
   having Use on it:

   ```yaml
   aap_inventory_replace_organization: platforms
   aap_inventory_replace:
     - {from: "rhel-hosts-old", to: "linux-hosts-idm", to_organization: "automation"}
   ```

   (`from_organization` the same way.) If one is not found, the job stops before it changes anything.
3. Optional: `aap_inventory_replace_only` (some templates and workflows, `*` and `?`; a workflow node goes with its
   workflow's name, a schedule with its template's), `aap_inventory_replace_max` (default 100: more moves stop the job
   before any write).
4. Launch it with Job type **Check**. It lists each move and a total:

   ```
   would move: job template 'Patch hosts': rhel-hosts-old -> linux-hosts-idm
   would move: workflow node 'Health check (in workflow Nightly)': rhel-hosts-old -> linux-hosts-idm
   6 would move (job template: 3, schedule: 1, workflow: 1, workflow node: 1)
   ```

   A *warning* under a move means its Limit names a group or host the new inventory does not have: that job would
   run on no host. Add the group to the new inventory, or change the Limit, before you run it.
5. Launch it again with Job type **Run**. Each move is listed as *moved*. If a write fails, the job stops there; the
   moves before it are listed, and a second run moves the rest.
6. Launch it once more: it should say *nothing uses those inventories*.

### Rename and attach credentials

One template - `AAP - set up credentials` (`playbooks/aap_credentials_setup.yml`), with only the **Red Hat Ansible
Automation Platform** credential (its user: **Admin** on the organization), any inventory, no Limit. It renames
credentials, and attaches them to job templates or takes them off - instead of editing each one by hand. It never
deletes a credential, and it never reads a secret: only names, IDs and types.

1. Make the template. Copy `aap/extra_vars/aap_credentials_setup.yml` into its Variables box.
2. Say what to do, by name. For example, to rename *Report website* and attach *AAP - site portal* to the portal's
   deploy job:

   ```yaml
   aap_credential_renames:
     "Report website": "Report website - nginx"
   aap_credential_attach:
     "AAP - site portal": ["Site portal - deploy"]
   ```

   `aap_credential_detach` takes a credential off templates, in the same shape.
3. Launch it with Job type **Check**. It lists each step: *would rename*, *would attach*, *already done*, or
   *NOT DONE* with why. Nothing is changed.
4. Read the list. A template that has a credential of the same type already (another *Red Hat Ansible Automation
   Platform* one, say) keeps it: *would replace 'AAP reader' - set aap_credential_replace_same_type: true*. Set that
   when the new one should take its place.
   *AAP - set up job templates* leaves it there too: *Site portal - deploy* and *Site portal - check* keep the AAP
   credential they have (`keep_attached: aap` in the catalog) - its output says *kept*, even with
   `aap_templates_overwrite: true`.
5. Launch it again with Job type **Run**. Success: each step says *done* (or *already done*).

When it changes nothing at all:

- A name that matches nothing, or a rename onto a name another credential has: the job fails and says which.
- A name two organizations have: set `aap_credential_organization` to the one to look in.
- A workflow named: a workflow has no credentials of its own in AAP - attach it to the job templates the workflow
  runs.

A write that fails part way stops the job; what was done before it is listed.

### Report website - copy

Only when report templates run in an execution environment that cannot reach the report website's server (no WinRM
or Kerberos in it) and `report_web_copy: true` is in `all.yml`. One template - `Report website - copy`
(`playbooks/report_web_copy.yml`) - in the execution environment your Windows jobs use, with the inventory that has
the web server (no Limit), its Machine credential (an account with Modify on the folder) and a **Red Hat Ansible
Automation Platform** credential (its user: **Organization Auditor** on the report templates' organizations).
*Concurrent jobs* off. Run it with **Check** first (it lists what it would copy), then for real, then give it a
schedule (every 15 minutes). [WEB_REPORTS.md](WEB_REPORTS.md), "The copy job".

### NetApp ONTAP health report

It reads the storage clusters' REST API, not your hosts: a read-only ONTAP account, a NetApp
ONTAP credential, one template. Follow [NETAPP.md](NETAPP.md).

### Cisco UCS inventory

It reads UCS Manager's XML API, not your hosts: a read-only UCS Manager account, a Cisco UCS Manager
credential, one template. Follow [UCS.md](UCS.md).

### VMware - VM placement snapshot

It reads every VM's host, cluster, datastores and power state every 60 minutes and keeps what changed in the report
database, so an outage review can name the VMs on a lost datastore or host, also for a past outage. Two credentials:
"VMware vCenter" (read-only is enough) and "Report database" (the writer). No Limit. Turn **off** *Enable concurrent
jobs*. Follow [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md#the-vms-of-a-past-outage).

### SolarWinds - snapshot

It reads SolarWinds every 10 minutes and keeps it in the report database, for the reports to read. Two credentials:
"SolarWinds (read-only)" and "Report database" (the writer). No Limit. Turn **off** *Enable concurrent jobs*. Follow
[REPORT_DATABASE.md](REPORT_DATABASE.md#the-solarwinds-snapshot-1960).

### SolarWinds - unmanage / re-manage hosts

Use `playbooks/solarwinds_node_manage.yml`. Attach **SolarWinds (manage nodes)**. Also attach **VMware vCenter** for a cluster. Leave Limit empty with Prompt on launch off. Enable the catalog survey. Dry run defaults to true. [Inputs and results](OPS_ACTIONS.md).

### VMware - host maintenance mode

Use `playbooks/vmware_host_maintenance.yml`. Attach **VMware vCenter**. Leave Limit empty with Prompt on launch off. Enable the catalog survey. Dry run defaults to true. [Inputs and results](OPS_ACTIONS.md).

### Active Directory - account lockout

For the service desk: is an account locked out, and which computer is locking it out (the DCs'
Security logs), with an optional unlock. The Windows inventory and execution environment, an
account that may read the DCs' Security logs, a survey that asks for the account, **Execute** for
the service desk team. Follow [ACTIVE_DIRECTORY.md](ACTIVE_DIRECTORY.md#account-lockout).

### Horizon 8 (VDI) jobs

They read a Connection Server's REST API, not your hosts: an AD account with a Horizon role, a
"Horizon API" credential, one template per job, two workflows with an approval. Follow
[HORIZON.md](HORIZON.md); run *Horizon - API test* first.

### Try each one

With a Limit of one host:

- **Troubleshoot**: `ts_area` = `disk`. Each command's output appears under a `### what it
  shows` line.
- **Patch hosts**: Job type **Check**. It lists what would be updated and changes nothing.
- **Certificate report**: read the table under `All certificates on all hosts, soonest expiry first`.

## Step 10. ServiceNow

**What.** An API account, its credential, and a test ticket that proves it works.

**Why.** The tickets step and the ServiceNow health check use ServiceNow's REST Table API with a
user name and password. No plugin or collection is installed.

**The whole setup, step by step, is in [SERVICENOW_SETUP.md](SERVICENOW_SETUP.md)**: the account to
ask for (with a request you can copy), the instance URL and every API call, the network path
(firewall, proxy, the DoD CA), the credential, the settings, the test ticket, and how to check the
ticket in ServiceNow. In short:

1. Ask the ServiceNow admins for an **integration account** (web service access only) with:
   - `itil` (or a role that can create and update incidents);
   - `mid_server` (or read on `ecc_agent`, `ecc_queue` and `ecc_agent_issue`), if you want the MID Server check.
2. Create the **ServiceNow API** credential (step 3) with the instance URL, for example
   `https://servicenow.example.mil`, and the account.
3. In your settings file (`playbooks/group_vars/all.yml`; the example inventory's
   `inventories/site/group_vars/all.yml` already has these two lines, so change the value in one
   place only), set who gets the tickets:
   ```yaml
   servicenow_assignment_group: Linux Operations   # a group that exists in ServiceNow
   servicenow_min_severity: warning                # or critical: tickets for critical findings only
   ```
4. Create **ServiceNow - test ticket** (step 9) and launch it, first as *Check*, then as *Run*.
   **You should see** six steps that say PASS, and a link to the test incident. It is resolved
   by the same job.
5. Launch **ServiceNow health** once: `API answers in N s`, then the MID Servers and their status. With the
   Windows inventory (a group `servicenow_mid_hosts`) and its Machine (Windows) credential, it checks the MID
   Server hosts too ([SERVICENOW_SETUP.md](SERVICENOW_SETUP.md#mid-servers)).
6. Run **AAP - set up job templates** (Check, then Run): it makes the *Daily health* workflow, and adds the
   `health_checks` survey question to *Health check* when it is missing - [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#the-job-makes-them-11070).
   Its tickets step then runs after every check.

Try it safely first: launch the workflow **without** the ServiceNow API credential on the
tickets template. The step then only prints `NOT CONNECTED - what would be opened` and sends
nothing.

## Step 11. Workflows and schedules

See [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md): *Daily health*, *Weekly compliance*,
*Patch with checks*, *Fix with approval (ACT)*, and when to schedule each.

**Going further, once the basics work:**

- ACT (the model): [ADDING_ACT.md](ADDING_ACT.md). If a model answers `HTTP 400`, see its section
  [Both endpoint formats and `:probe`](ADDING_ACT.md#both-endpoint-formats-and-probe-act-0619-and-newer).
- Letting ACT run fixes you trust without asking: [APPROVED_COMMANDS.md](APPROVED_COMMANDS.md).
- Every setting you can change, and where to put it: [VARIABLES.md](VARIABLES.md) and [VARIABLES_REFERENCE.md](VARIABLES_REFERENCE.md) (in print: the *Settings Reference* PDF).
- MariaDB and MySQL checks (also in podman containers): [MARIADB.md](MARIADB.md).

## Step 12. Who can do what

Open a template or workflow → **User Access** (or **Team Access**) → **Add roles**:

| Role | Can |
|---|---|
| Execute | launch it (and answer its survey) |
| Approve | approve or deny its approval steps (workflows) |
| Read | see it and its job output |
| Admin | change it |

For example, give the help desk **Execute** on *Troubleshoot*, and only the server team
**Execute** on *Patch hosts* and **Approve** on the patch workflow.

## If something goes wrong

| You see | It means | Do |
|---|---|---|
| Project sync fails | wrong URL, branch or Git credential | open the sync job and read the last lines |
| `UNREACHABLE! ... Permission denied (publickey)` | SSH key or user wrong for that host | check the Machine credential; test `ssh svc_aap@host` from a workstation |
| `Missing sudo password` / `a password is required` | sudo wants a password | put it in the Machine credential (Privilege Escalation Password) |
| `Unknown check(s): ...` | a survey choice that is not a check name | fix the survey choices (step 6) |
| `the <name> check could not run: ...` | that check hit an error. The others still ran | the message says why, often a missing command such as `semanage` |
| `skipped: the MariaDB/MySQL check is off for <host>` | the database check only runs on database hosts | add the host to `mariadb_hosts`, `mysql_hosts` or `database_hosts` in the inventory, or name its container ([MARIADB.md](MARIADB.md)) |
| Findings you do not care about | defaults do not fit that host | step 8: change the setting for its group or host |
| `NOT CONNECTED - what would be opened` | the tickets template has no ServiceNow API credential | attach it (step 10) |
| Tickets step fails: `No check results reached this job` | the check step before it failed before checking any host, or it was launched on its own | read the first red job in the workflow; run the tickets step only inside a workflow |
| `SA-LIMIT-01: this job runs on the AAP side and ignores no Limit` | a controller-side (`localhost`) job such as **STIG Manager - update** or **Report website - copy** was launched with a **Limit** that leaves out `localhost` (a Limit set on the template, *Prompt on launch* for Limit ticked on a workflow step, or a hand-made template such as `"STIG Manager update"` not managed by the catalog). Without this guard, Ansible would print `skipping: no hosts matched` and end green with nothing written | clear the template's **Limit** field, untick **Prompt on launch** for Limit on the template (and clear any Limit on its workflow node), and run again. Re-running **AAP - set up job templates** automatically clears a non-empty Limit or Limit prompt on catalog no-Limit templates and lists hand-made templates running the same playbook as `not from the catalog - check Limit` |
| `The job's Limit (...) leaves out localhost` | the job does its work on the AAP side (`localhost`) - the network config and network certificate jobs and the mail relay jobs: a Limit without `localhost` would skip it and end green. The other jobs need no `localhost` in a Limit (*ServiceNow health* since 1.0.0) | add `,localhost` to the Limit (`sw01,localhost`), or clear the Limit (the network jobs: `net_config_only`, `net_cert_only`) |
| A controller step (tickets, POA&M) shows `skipping: no hosts matched` | its template prompts for a Limit and the workflow passed one | untick Prompt on launch for Limit on that template (step 9) |
| A VMware job or report fails | see the troubleshooting tables | [VMWARE.md](VMWARE.md), "Troubleshooting" |
| No email, or an email error | see the troubleshooting table | [EMAIL_REPORTS.md](EMAIL_REPORTS.md), "Troubleshooting" |
