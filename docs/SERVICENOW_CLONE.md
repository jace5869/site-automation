# ServiceNow Database Clone-Down (PROD to DEV)

Clones a self-hosted ServiceNow MariaDB 10.6 database running in Podman containers from **PROD** to **DEV** using one gated AAP workflow (`ServiceNow - clone PROD to DEV`).

The workflow follows the proven site procedure while making every stage repeatable, fail-fast, and verifiable:

- **DEV `sys_id` preservation:** all 39 DEV keep-tables (`snclone_keep_tables`, including the site-specific SAML user import table `snclone_saml_import_table`) are exported in full from frozen DEV and re-imported after the PROD restore, then verified table-by-table against exact `COUNT(*)` and sorted `sys_id` list SHA-256.
- **Stop before export:** DEV ServiceNow systemd units are stopped before DEV export so no writes occur while keep-tables are exported.
- **Four verified workflow approval gates (`SA-SNCL-25`):** every destructive or service stage (`04 stop DEV`, `07 drop/create`, `08 restore`, `10 re-import`, `11 apply props`, `12 resets`, `13 SSO`, `14 SAML`, `15 start DEV`) passes ONLY on an explicit positive gate result confirming it runs inside THIS exact workflow job (`awx_workflow_job_id` + `awx_job_id`) whose numeric `workflow_job_template` ID from the AAP API equals `snclone_workflow_template_id` (never matched by display name), and that its preceding approval node identifier in THAT workflow job has status `successful`/`approved` (Check mode exempt).
- **Non-root in-container client credentials & zero secrets on NFS or logs:** routine DB client rules run inside the container as non-root `snclone_container_client_user` (default `mysql`, **never** container root). The one-time admin job **ServiceNow clone - set up access** writes `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owned by `mysql`; temp files created via `mktemp`/`O_EXCL|O_CREAT`, `0600`, in root-only `/root/.snclone/tmp`) inside each container (`snclone_prod_client_cnf` / `snclone_dev_client_cnf`), reports `mysql.global_priv` `unix_socket`/`ed25519+unix_socket` accounts for `root`/`mysql`, and copies the optional DEV property script with `O_NOFOLLOW` + root-only stat checks. Every clone stage runs `podman exec -i -u mysql <ctr> mariadb --defaults-file=/etc/snclone/svc_aap.cnf ...` (ignoring container `/root/.my.cnf`) — no credentials are ever written to shared NFS, and AAP DB credential types are only needed by `set up access`. Only the DEV property-script rule stays container root (DEV only, admin-copied script). No `podman cp`, no container shell, no `-u 0` for `svc_aap`. All dumps, exports, markers, and raw error logs are created with `umask 077` / `0600`; property SQL is deleted right after apply; raw stderr is never emitted to AAP output (only error number/SQLSTATE + stage + table + code + `0600` log path).
- **Per-run lock, write-once preflight identity, marker-first cleanup, strict identity & data checks:** one per-run `O_EXCL` lock file (`.snclone.lock`) is created at stage start and removed in `finally` (concurrent stages on the same `run_id` refuse with `SA-SNCL-11`). Preflight refuses if any later-stage marker (or existing preflight marker) already exists for that run ID (identity is write-once). Every downstream stage FIRST deletes its own marker before checking predecessors, checksums, or identity (except write-once `dev_export`). Preflight records DEV host, container ID, `server_uuid`, `@@hostname`, exact-case DB name, and keep-table list; every write stage re-verifies ALL of them with exact schema case (no case folding). DROP validates the PROD dump marker's complete row-data evidence (`non_empty_prod_tables` + `insert_tables` + `insert_table_count`; old-format markers refused with `SA-SNCL-04`), compares against preflight's saved keep-table list (refusing if settings changed), and re-verifies every expected export file and its SHA-256. PROD dump records `INSERT INTO` tables and refuses if any non-empty PROD table has no `INSERT INTO`. Client stdin streams check write, flush, and close errors (failing the stage even if the client exits 0). Accepted residual risks (including a DB writer committing to a keep table between export and DROP while DEV front ends are stopped) are documented in [docs/SERVICENOW_CLONE_ACCESS.md](SERVICENOW_CLONE_ACCESS.md#what-svc_aap-can-still-do).
- **DEV snapshots taken by the workflow (1.157.0):** PROD and DEV are two separate single database VMs; PROD is only read, so only the DEV database VM (`snclone_dev_vm_name`) is snapshotted. **ServiceNow clone - snapshot DEV** takes a disk-only (no memory) snapshot `snclone-<run>-pre` after 02 PROD dump and `snclone-<run>-post` after 08 restore PROD, each before its approval; a failed snapshot stops the workflow before anything is dropped (`SA-SNCL-26`). Step 15's report lists both: delete them once DEV is confirmed.
- **Check mode on every stage:** running any stage in Check mode prints the planned actions and changes nothing.

---

## Workflow Stages and Approval Gates

Workflow name: **`ServiceNow - clone PROD to DEV`**

| Step | Node / Template | Playbook | What it does |
|---|---|---|---|
| 0 | **ServiceNow clone - check access** | `playbooks/servicenow_clone_check_access.yml` | Read-only (first node of workflow and runnable standalone). Verifies SSH, least-privilege sudoers (`sudo -n -l` parse), `podman inspect`, in-container `snclone_*_client_cnf` (`mariadb --defaults-file=... -e 'SELECT 1'`), exact `SHOW GRANTS`, MariaDB `10.6.x`, dump client binaries, and host `0600` backup dir write access (`SA-SNCL-19`..`24`). |
| 1 | **ServiceNow clone - 01 preflight** | `playbooks/servicenow_clone_preflight.yml` | Read-only (also dry run). Verifies PROD and DEV reachability, running Podman containers, MariaDB `10.6.x` (warns on other versions), `PROD != DEV` (host+container+db and `server_uuid`/`@@hostname`), exact-case DB existence, all 39 keep tables in DEV, backup mount and free space (`>= PROD data+index * 1.3` and `sys_attachment_doc` headroom), in-container option files, and DEV systemd units. Creates `<backup>/<run_id>/plan.json` and `stage_01_preflight.json` (saving the resolved keep-table list). |
| 2 | **ServiceNow clone - 02 PROD dump** | `playbooks/servicenow_clone_prod_dump.yml` | Queries PROD base tables (`> 0`) and which tables have rows (`SELECT EXISTS`), streams `mariadb-dump` (`--single-transaction --no-tablespaces --hex-blob --default-character-set=utf8mb4`, plus `--skip-triggers` when `snclone_dump_skip_triggers: true`) to a `0600` `.sql.gz` file on the host, checks dump exit code directly, verifies gzip integrity, `-- Dump completed` trailer, `CREATE TABLE` count == PROD base-table count, `INSERT INTO` present for every non-empty PROD table, and SHA-256 on both mounts. |
| 2a | **ServiceNow clone - snapshot DEV** (`snclone_snapshot_kind: pre`) | `playbooks/servicenow_clone_snapshot_dev.yml` | AAP side, VMware vCenter credential (plus Machine to read the run's preflight marker on the DEV DB host). Refuses (`SA-SNCL-26`) without a preflight marker for the run, when `snclone_dev_vm_name` names 0 or more than 1 VM, when the VM's guest host name (VMware Tools) is known and is not `snclone_dev_host` (short name or FQDN, any case), or when a snapshot of that name exists. Takes `snclone-<run>-pre` of the DEV VM: disk only, no memory (quiesced only with `snclone_dev_vm_quiesce: true`); the description records the AAP job, user and run ID. Check mode takes nothing. |
| 3 | **Approval:** `DEV pre-restore snapshot taken (no memory)` | *(manual gate)* | The workflow took snapshot snclone-<run>-pre: check it in vCenter, then approve. |
| 4 | **ServiceNow clone - 04 stop DEV** | `playbooks/servicenow_clone_stop_dev.yml` | Verifies workflow approval `DEV pre-restore snapshot taken (no memory)` (`SA-SNCL-25`). Runs `systemctl stop` on `snclone_dev_app_units` across the separate DEV front-end VM(s) (`snclone_dev_app_hosts`) and verifies every unit is `inactive`. |
| 5 | **ServiceNow clone - 05 DEV export** | `playbooks/servicenow_clone_dev_export.yml` | **Write-once per run** under `.snclone.lock` (refuses if already sealed or if drop/restore has started). Re-checks DEV units are inactive and DEV target identity. Streams each of the 39 keep-tables from `mariadb-dump` to `0600` host files, checks dump exit code directly, verifies size, `CREATE TABLE`, and `-- Dump completed`. Records `COUNT(*)` and sorted `sys_id` SHA-256 per table, `SHOW CREATE DATABASE`, `glide.authenticate.sso.redirect.idp`, active `sso_properties`, and keystore hashes. When `snclone_property_script_source` is configured, runs the admin-installed `/root/.snclone/sys_prop_script.sh` inside the DEV container via the exact rule `sudo -n podman exec -i <dev ctr> /bin/sh /root/.snclone/sys_prop_script.sh` (stdin closed; stdout = `UPDATE` statements), strictly validates every line (`UPDATE sys_properties SET value = '...' WHERE name = '...'` or `WHERE sys_id = '<32 hex>';` and `--` comments only; rejects any line containing a backslash — apply backslash values by hand), and writes `0600` `dev_sys_prop_updates.sql` (when `snclone_property_script_source` is empty, skips and prints the manual step). |
| 6 | **Approval:** `drop DEV database` | *(destructive gate)* | Destructive: review run ID, PROD/DEV ends, export SHA-256s, counts and property names before approving. |
| 7 | **ServiceNow clone - 07 drop and create DEV** | `playbooks/servicenow_clone_drop_create.yml` | Acquires `.snclone.lock`, deletes own marker first, verifies workflow approval `drop DEV database` (`SA-SNCL-25`), DEV units inactive, ALL 5 saved DEV identity fields (exact schema case, `!= PROD`), compares current settings and export manifest against preflight's saved keep-table list (refuses if they differ), requires EVERY expected export file and PROD dump file present with saved SHA-256 re-verified, and checks live DEV keep-table counts + `sys_id` SHA-256s == sealed export right before DROP. Drops and recreates DEV with saved charset/collation. |
| 8 | **ServiceNow clone - 08 restore PROD** | `playbooks/servicenow_clone_restore_prod.yml` | Acquires `.snclone.lock`, deletes own marker first, verifies workflow approval `drop DEV database` (`SA-SNCL-25`) and ALL 5 DEV identity fields. Opens the host PROD dump file once, verifies SHA-256, gzip integrity, `CREATE TABLE` count, and `INSERT INTO` presence for every non-empty PROD table on that handle, rewinds, and streams directly into `podman exec -i` `mariadb` stdin (checking write/flush/close errors even if exit is 0). Verifies restored DEV base-table count and row presence match PROD. |
| 8a | **ServiceNow clone - snapshot DEV** (`snclone_snapshot_kind: post`) | `playbooks/servicenow_clone_snapshot_dev.yml` | The same checks as 2a, then takes `snclone-<run>-post` of the DEV VM (PROD base before the DEV keep-table re-import). |
| 9 | **Approval:** `post-restore snapshot taken` | *(manual gate)* | The workflow took snapshot snclone-<run>-post: check it in vCenter, then approve. |
| 10 | **ServiceNow clone - 10 reimport DEV tables** | `playbooks/servicenow_clone_reimport_dev.yml` | Verifies workflow approval `post-restore snapshot taken` (`SA-SNCL-25`) and DEV identity. Opens each host export file once, verifies SHA-256, rewinds, streams directly into `podman exec -i` `mariadb` stdin fail-fast, and verifies per kept table that `COUNT(*)` and sorted `sys_id` SHA-256 match stage 05. |
| 11 | **ServiceNow clone - 11 apply property updates** | `playbooks/servicenow_clone_apply_props.yml` | Verifies workflow approval `post-restore snapshot taken` (`SA-SNCL-25`) and DEV identity. Reads `dev_sys_prop_updates.sql` once, verifies SHA-256, re-validates every line against the strict `UPDATE sys_properties` allow-list, streams to `mariadb` stdin fail-fast, and removes `dev_sys_prop_updates.sql` immediately on success. |
| 12 | **ServiceNow clone - 12 runtime resets and mail off** | `playbooks/servicenow_clone_resets.yml` | Verifies workflow approval `post-restore snapshot taken` (`SA-SNCL-25`) and DEV identity. Refuses unless reset list is **exact** 3 runtime tables (`sys_ha_database`, `sys_cluster_state`, `sys_status`) with zero keep-table overlap; truncates and verifies `= 0`. Sets both email properties to `'false'` (exact 2 rows required). |
| 13 | **ServiceNow clone - 13 SSO redirect** | `playbooks/servicenow_clone_sso.yml` | Verifies workflow approval `post-restore snapshot taken` (`SA-SNCL-25`) and DEV identity. Sets `glide.authenticate.sso.redirect.idp` to the value saved from DEV in stage 05 only when that exact `sys_id` exists and has `active = 1` in `sso_properties` (never guesses). |
| 14 | **ServiceNow clone - 14 SAML URLs** | `playbooks/servicenow_clone_saml.yml` | Verifies workflow approval `post-restore snapshot taken` (`SA-SNCL-25`) and DEV identity. Updates `saml2_update1_properties` `issuer`, `service_url`, and `audience` to DEV URLs only on rows matching `snclone_saml_prod_domain`. |
| 15a | **Approval:** `start DEV` | *(manual gate)* | Review verified counts, mail off, SSO redirect and SAML URLs before starting DEV ServiceNow units. |
| 15b | **ServiceNow clone - 15 start DEV and verify** | `playbooks/servicenow_clone_start_dev.yml` | Verifies workflow approval `start DEV` (`SA-SNCL-25`) and DEV identity. Verifies runtime tables `= 0`, mail flags `= 'false'`, SSO redirect `== saved active DEV IdP`, and every kept table `COUNT(*) == exported count` **before** starting DEV units (fails with `SA-SNCL-18` on any mismatch), starts units, verifies active, re-verifies DB, and publishes the house-rules report. |

Workflow drawing (success edges only; any failed node stops the workflow there):

```text
check access -> 01 preflight -> 02 PROD dump -> snapshot DEV (pre)  -> [approval 1: DEV pre-restore snapshot taken (no memory)]
  -> 04 stop DEV -> 05 DEV export -> [approval 2: drop DEV database]
  -> 07 drop and create DEV -> 08 restore PROD -> snapshot DEV (post) -> [approval 3: post-restore snapshot taken]
  -> 10 reimport -> 11 props -> 12 resets -> 13 SSO -> 14 SAML -> [approval 4: start DEV] -> 15 start DEV and verify
```

---

## Setup in AAP

1. **Create the custom credential types** (used ONLY by **ServiceNow clone - set up access**; full OS + MariaDB `svc_aap` guide: [docs/SERVICENOW_CLONE_ACCESS.md](SERVICENOW_CLONE_ACCESS.md) and `guides/Site-Automation-ServiceNow-Clone-Access-Guide.pdf`):
   - `aap/credential_types/servicenow_clone_prod_db.yml` -> **ServiceNow clone PROD database** *(attach ONLY to **ServiceNow clone - set up access**)*
   - `aap/credential_types/servicenow_clone_dev_db.yml` -> **ServiceNow clone DEV database** *(attach ONLY to **ServiceNow clone - set up access**)*
   - `aap/credential_types/servicenow_clone_prod_admin_db.yml` -> **ServiceNow clone PROD DB admin** *(attach ONLY to **ServiceNow clone - set up access**, never reused for DEV)*
   - `aap/credential_types/servicenow_clone_dev_admin_db.yml` -> **ServiceNow clone DEV DB admin** *(attach ONLY to **ServiceNow clone - set up access**, never reused for PROD)*

2. **Database accounts and grants (least privilege, automated by admin-run `ServiceNow clone - set up access`):**
   - **PROD reader account:** read-only on the escaped PROD schema only (`TRIGGER` is needed to dump trigger definitions on 10.6; no `LOCK TABLES` because `--single-transaction`; no `EVENT` because events are not dumped; no `PROCESS` because `--no-tablespaces`):
     ```sql
     GRANT SELECT, SHOW VIEW, TRIGGER ON `servicenow\_prod`.* TO 'svc_aap'@'localhost';
     ```
   - **DEV clone account:** scoped strictly to the exact DEV schema (escape underscores with `\_` so wildcards cannot match sibling schemas; covers `DROP`/`CREATE DATABASE` for that one schema):
     ```sql
     GRANT ALL PRIVILEGES ON `servicenow\_dev`.* TO 'svc_aap'@'localhost';
     ```
   - Have an admin run **ServiceNow clone - set up access** (Check first, then Run; proves `PROD != DEV` before touching either database) to create/update `svc_aap@localhost`, then run **ServiceNow clone - check access** as `svc_aap` to verify SSH, locked-down `/etc/sudoers.d/svc_aap`, containers, `SHOW GRANTS`, MariaDB `10.6.x`, client/dump binaries, and backup mount readability.

3. **Configure site settings** in `playbooks/group_vars/all.yml` (placeholders shown):

   ```yaml
   snclone_site_label: "SITEA"
   snclone_prod_host: "sndb-prod01.corp.example.mil"
   snclone_prod_container: "mariadb"
   snclone_prod_db: "servicenow_prod"
   snclone_dev_host: "sndb-dev01.corp.example.mil"
   snclone_dev_container: "mariadb"
   snclone_dev_db: "servicenow_dev"
   snclone_backup_container_dir: "/backup"
   snclone_backup_host_dir: "/mnt/nfs_share/mariadb_backup"
   snclone_dev_app_hosts:
     - "snapp-dev01.corp.example.mil"
   snclone_dev_app_units:
     - "servicenow-dev.service"
   snclone_saml_import_table: "u_imp_saml_user_example"
   snclone_property_script_source: "/root/generate_sys_prop_updates.sh"
   snclone_saml_issuer: "https://dev.corp.example.mil"
   snclone_saml_service_url: "https://dev.corp.example.mil/navpage.do"
   snclone_saml_audience: "https://dev.corp.example.mil"
   snclone_saml_prod_domain: "corp.example.mil"
   snclone_dev_vm_name: "SNDB-DEV01"          # the DEV database VM's exact name in vCenter (required)
   ```

4. **Create templates and workflow from the catalog:** run **AAP - set up job templates** with:

   ```yaml
   aap_templates_only:
     - "ServiceNow clone - *"
     - "ServiceNow - clone PROD to DEV"
   ```

   Attach the `svc_aap` Linux **Machine** credential to the routine clone templates and the **Red Hat Ansible Automation Platform** credential to the approval-gated templates (`04`, `07`, `08`, `10`..`15`), attach the **VMware vCenter** credential (plus the `svc_aap` **Machine** credential, to read the run's preflight marker) to **ServiceNow clone - snapshot DEV**, and set `snclone_workflow_template_id` in `group_vars/all.yml` to the exact numeric AAP `workflow_job_template` ID of **ServiceNow - clone PROD to DEV**. Attach the four DB credential types **only** to **ServiceNow clone - set up access** (which writes `/etc/snclone/svc_aap.cnf`, dir `0700`, file `0600`, owned by `mysql` inside each container).

---

## Settings Reference

All settings live in `roles/servicenow_clone/defaults/main.yml` and can be overridden in `playbooks/group_vars/all.yml`:

| Setting | Default | Purpose |
|---|---|---|
| `snclone_prod_host` / `snclone_dev_host` | `""` | Inventory hostnames for the PROD and DEV MariaDB Podman hosts. |
| `snclone_prod_container` / `snclone_dev_container` | `"mariadb"` | Podman container names on PROD and DEV. |
| `snclone_prod_container_user` / `snclone_dev_container_user` | `""` | Optional rootless Podman owner account on PROD or DEV. |
| `snclone_prod_db` / `snclone_dev_db` | `""` | Physical MariaDB schema names (provided in `group_vars`). |
| `snclone_container_client_user` | `"mysql"` | Non-root OS user inside the PROD/DEV MariaDB containers used by `svc_aap` (`podman exec -i -u mysql <ctr> mariadb\|mariadb-dump`; never `root`/`0`). |
| `snclone_prod_client_cnf` / `snclone_dev_client_cnf` | `"/etc/snclone/svc_aap.cnf"` | Fixed in-container MariaDB client option file path (dir `0700`, file `0600`, owned by `snclone_container_client_user`; written by admin **ServiceNow clone - set up access**; never placed on shared NFS). |
| `snclone_workflow_template_id` | `0` | Exact numeric AAP `workflow_job_template` ID of **ServiceNow - clone PROD to DEV** (required by workflow approval gate `SA-SNCL-25`; never matched by display name). |
| `snclone_dump_skip_triggers` | `false` | Pass `--skip-triggers` to PROD `mariadb-dump` so a DBA can grant PROD `SELECT, SHOW VIEW` only (no `TRIGGER`); trade-off: DEV gets PROD triggers only when restored from a full dump. |
| `snclone_backup_container_dir` | `"/backup"` | Mounted NFS backup directory inside the DEV container. |
| `snclone_prod_backup_container_dir` | `snclone_backup_container_dir` | Mounted NFS backup directory inside the PROD container. |
| `snclone_backup_host_dir` | `"/mnt/nfs_share/mariadb_backup"` | Host path of the shared NFS backup directory on the DEV DB host. |
| `snclone_run_id` | `""` | Run directory name under the backup path (auto-generated in Europe/Berlin time on preflight; pass on resume). |
| `snclone_space_factor` | `1.3` | Free-space multiplier vs PROD `data_length + index_length`. |
| `snclone_require_mount` | `true` | Refuse when `snclone_backup_host_dir` sits on `/` (unmounted NFS fallback). |
| `snclone_dev_app_hosts` | `[]` | Inventory hostnames of DEV ServiceNow application nodes. |
| `snclone_dev_app_units` | `["servicenow-dev.service"]` | Systemd unit name(s) stopped before export and started at the end. |
| `snclone_saml_import_table` | `""` | Physical name of the site-specific SAML user import table (no `.sql` suffix; empty refuses with `SA-SNCL-06`). |
| `snclone_keep_tables` | *(39 tables)* | Default 39 DEV keep-tables (`sys_properties`, KMF, attachments, certs, SSO/SAML, ECC, MID, and `<site_saml_user_import_table>`). |
| `snclone_property_script_source` | `""` | Path on the DEV DB VM to the site `sys_properties` script copied by admin **ServiceNow clone - set up access** into the DEV container at `/root/.snclone/sys_prop_script.sh` (dir `0700`, file `0700`, owner `root`; SHA-256 verified at set-up time). Stage 05 runs it with `sudo -n podman exec -i <dev ctr> /bin/sh /root/.snclone/sys_prop_script.sh` (stdin closed) and validates every output line against the strict backslash-free `UPDATE sys_properties` allow-list. Empty = skip and print the manual step. |
| `snclone_saml_issuer`, `snclone_saml_service_url`, `snclone_saml_audience` | `""` | Full DEV `https://` SAML URLs written to matching rows of `saml2_update1_properties`. |
| `snclone_saml_prod_domain` | `""` | PROD domain substring matched against `saml2_update1_properties`. |
| `snclone_runtime_reset_tables` | `[sys_ha_database, sys_cluster_state, sys_status]` | Runtime state tables truncated in stage 12 and verified empty. |
| `snclone_email_disable_properties` | `[glide.email.read.active, glide.email.smtp.active]` | Email properties set to `'false'` in stage 12 (exact 2 rows required). |
| `snclone_expected_mariadb_prefix` | `"10.6."` | Expected MariaDB version prefix (warns on mismatch). |
| `snclone_dev_vm_name` | `""` | **Required** for **ServiceNow clone - snapshot DEV**: the DEV database VM's exact name in vCenter (no wildcards). Its guest host name, when VMware Tools reports one, must be `snclone_dev_host`. |
| `snclone_dev_vm_quiesce` | `false` | Quiesce the DEV VM's file systems through VMware Tools for its two snapshots (never memory). |
| `snclone_snapshot_kind` | `""` | `pre` or `post`: set by the workflow's two snapshot nodes (survey answer when run by hand); empty refuses (`SA-SNCL-26`). |

---

## Error Codes and Troubleshooting

Every coded failure prints two lines: the short code + action and a redacted `Cause:` line.

### SA-SNCL-01
**Target identity invalid or changed.**
- **Cause:** `snclone_prod_*` and `snclone_dev_*` resolve to the same host/container/database, share the same `server_uuid` or `@@hostname`, a host is missing/unreachable, or DEV identity changed between preflight and `drop_create`.
- **Fix:** Verify `snclone_prod_host`, `snclone_dev_host`, container names, and database names in `group_vars/all.yml`, then rerun stage 01 preflight.

### SA-SNCL-02
**MariaDB container is missing or stopped.**
- **Cause:** `podman inspect` reports the PROD or DEV container is missing or not in `running` state.
- **Fix:** Start the MariaDB container (`podman start mariadb`) and verify `snclone_prod_container` / `snclone_dev_container` (and `*_container_user` for rootless Podman).

### SA-SNCL-03
**DEV export failed proof.**
- **Cause:** `mysqldump`/`mariadb-dump` returned non-zero, produced an empty file, lacked `CREATE TABLE` or `-- Dump completed`, or a DEV export file's SHA-256 changed before drop/re-import.
- **Fix:** Check DEV MariaDB logs and NFS backup mount health, then revert DEV to snapshot `snclone-<run>-pre` (taken by the workflow before approval 1) and launch the workflow again with an empty Run ID (a new run).

### SA-SNCL-04
**PROD dump or base restore failed / partial.**
- **Cause:** `mariadb-dump` returned non-zero, `gzip` check failed, `-- Dump completed` trailer was missing, dump file SHA-256 changed, any non-empty PROD table lacked an `INSERT INTO` statement in the dump (schema-only dump), stdin pipe write/flush/close failed during restore, or restored DEV base-table count or row presence did not match PROD.
- **Fix:** Hold DEV (do not start ServiceNow). If failure occurred in stage 02 (DEV untouched), launch the workflow again with an empty Run ID. If failure occurred in stage 08 or later, revert DEV to snapshot `snclone-<run>-pre`, then launch the workflow again with an empty Run ID (a new run; stages 04, 07, 08 and 10-15 run only inside the workflow).

### SA-SNCL-05
**DEV row identity differs after re-import.**
- **Cause:** Re-importing a DEV keep-table SQL file failed, or the post-reimport `COUNT(*)` or sorted `sys_id` list SHA-256 did not match stage 05's DEV export baseline.
- **Fix:** Keep DEV ServiceNow stopped. Inspect the named table in the `Cause:` line and verify the export file in `<backup>/<run_id>/dev_exports/`. Revert DEV to snapshot `snclone-<run>-post` (taken by the workflow after stage 08) before retrying stage 10.

### SA-SNCL-06
**Site SAML user import table (`snclone_saml_import_table`) is empty or invalid.**
- **Cause:** `snclone_saml_import_table` is blank, ends with `.sql`, or contains characters outside `^[A-Za-z0-9_]+$`.
- **Fix:** Set `snclone_saml_import_table` in `group_vars/all.yml` to the exact physical table name in DEV (without `.sql`).

### SA-SNCL-07
**Invalid database/table identifier or missing table/database.**
- **Cause:** A database or keep-table name fails `^[A-Za-z0-9_]+$` (for example a trailing `.sql` suffix or duplicate), `snclone_prod_db` or `snclone_dev_db` does not exist, or one or more keep tables are missing in DEV.
- **Fix:** Compare `snclone_keep_tables` against `SHOW TABLES` in DEV and fix the table name in `group_vars/all.yml`.

### SA-SNCL-08
**Insufficient free space or unmounted backup directory.**
- **Cause:** `snclone_backup_host_dir` sits on `/` while `snclone_require_mount: true`, is not writable, or has less free space than `PROD data+index * snclone_space_factor` (with `sys_attachment_doc` headroom).
- **Fix:** Verify the NFS share is mounted (`findmnt <snclone_backup_host_dir>`) and free space is sufficient.

### SA-SNCL-09
**In-container client option file unreadable or authentication failed.**
- **Cause:** `snclone_prod_client_cnf` / `snclone_dev_client_cnf` (default `/etc/snclone/svc_aap.cnf`) is missing, unreadable, wrong mode/owner (must be dir `0700`, file `0600`, owned by non-root `snclone_container_client_user`), or failed `SELECT 1` authentication inside the container.
- **Fix:** Run **ServiceNow clone - set up access** as an admin to write `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owner `mysql`) inside each container and verify `SELECT 1`.

### SA-SNCL-10
**DEV ServiceNow systemd unit not found or app host missing.**
- **Cause:** `snclone_dev_app_hosts` is empty, unreachable, or `systemctl list-unit-files` / `systemctl cat` cannot find a unit in `snclone_dev_app_units`.
- **Fix:** Verify `snclone_dev_app_hosts` and exact systemd unit name(s) on each DEV app server.

### SA-SNCL-11
**Missing/invalid run ID, write-once preflight conflict, missing predecessor marker, or concurrent stage lock held.**
- **Cause:** Preflight was re-run with an existing `snclone_run_id` that already has a preflight or later-stage marker (identity is write-once), a downstream stage was launched without `snclone_run_id`, before its predecessor stage completed cleanly, with a tampered output SHA-256, or while another stage already holds `<backup>/<run_id>/.snclone.lock`.
- **Fix:** Leave `snclone_run_id` empty to start a new run, wait for any active stage to finish (never run concurrent stages on the same run), run the predecessor stage cleanly, or pass the existing `snclone_run_id` when resuming from the next incomplete stage.

### SA-SNCL-12
**DEV ServiceNow unit failed to stop or is still active.**
- **Cause:** `systemctl stop` failed, timed out after `snclone_unit_wait_seconds`, or a unit restarted before stage 05 or stage 07.
- **Fix:** Check `systemctl status` and `journalctl -u <unit>` on the DEV app host(s) and stop any auto-restart timers before retrying.

### SA-SNCL-13
**Property update script error, unsafe source file, disallowed SQL, or backslash line.**
- **Cause:** `snclone_property_script_source` is missing/unreadable/empty, is a symlink (`O_NOFOLLOW`), or has a source file or ancestor directory not owned by `root` or writable by group/others/`svc_aap` during `set up access`; `/root/.snclone/sys_prop_script.sh` is missing or exited non-zero inside the DEV container during stage 05; emitted any line containing a backslash (`\`) or anything other than single-line `UPDATE sys_properties SET value = '...' WHERE name = '...'` (or `WHERE sys_id = '<32 hex>';`) and `--` comments; changed SHA-256 between stages 05 and 11; or failed fail-fast execution.
- **Fix:** Place `snclone_property_script_source` in a root-owned non-writable directory (e.g. `/root/generate_sys_prop_updates.sh`, mode `0700 root:root`, no symlinks), run **ServiceNow clone - set up access** as admin to copy it into `/root/.snclone/sys_prop_script.sh` (`0700 root`), inspect the `0600` error log on the DEV host, or clear `snclone_property_script_source` to skip and run manual property updates. Any property value containing a backslash (`\`) is rejected by the validator — apply such values by hand on DEV.

### SA-SNCL-14
**Runtime state table reset failed.**
- **Cause:** `TRUNCATE TABLE` failed or row count remained non-zero on `sys_ha_database`, `sys_cluster_state`, or `sys_status`.
- **Fix:** Verify all DEV ServiceNow nodes are stopped and check MariaDB error logs, then retry stage 12.

### SA-SNCL-15
**Email disable properties check failed.**
- **Cause:** `sys_properties` did not contain exactly 2 rows for `glide.email.read.active` and `glide.email.smtp.active`, or post-update values did not read back as `'false'`.
- **Fix:** Keep DEV stopped and inspect `SELECT sys_id, name, value FROM sys_properties WHERE name IN ('glide.email.read.active','glide.email.smtp.active');`.

### SA-SNCL-16
**SSO redirect IdP missing or inactive.**
- **Cause:** The `glide.authenticate.sso.redirect.idp` value captured from DEV in stage 05 was empty, did not exist uniquely in `sso_properties`, or was not `active = 1`. The automation never guesses by picking the first active row.
- **Fix:** Run the generic SSO troubleshooting queries below on DEV, confirm and activate the intended DEV IdP, then retry stage 13.

### SA-SNCL-17
**SAML URL configuration invalid or update failed.**
- **Cause:** Only part of `snclone_saml_*` was configured, a URL is not a full `https://` URL, or `saml2_update1_properties` update failed.
- **Fix:** Set all four `snclone_saml_*` settings (or leave all four empty to skip) and retry stage 14.

### SA-SNCL-18
**DEV start or final verification failed.**
- **Cause:** `systemctl start` failed or timed out, or the post-start DB read found email flags not `'false'` or SSO redirect not pointing to the saved active DEV IdP.
- **Fix:** Stop DEV if mail flags are not `'false'`, inspect `systemctl status` and DEV DB state, and resolve before releasing DEV.

### SA-SNCL-19
**Sudoers check failed (`sudo -n -l` parse).**
- **Cause:** `sudo -n -l` required a password or failed, a required exact `podman inspect` / `podman exec -i -u mysql <ctr> mariadb|mariadb-dump` / DEV `/bin/sh /root/.snclone/sys_prop_script.sh` (when configured) or DEV app `systemctl stop|start|is-active` rule is missing, a DB VM was listed in `snclone_dev_app_hosts`, or a forbidden rule (container-root client exec missing `-u mysql`, `podman cp`, `-u 0`, `-u root`, arbitrary shell or extra args, property script rule on PROD, wildcard `inspect --format *`, `systemctl` on a DB VM, `ALL`) is allowed.
- **Fix:** Install the locked-down `/etc/sudoers.d/svc_aap` drop-in from `docs/SERVICENOW_CLONE_ACCESS.md`, validate with `sudo visudo -cf /etc/sudoers.d/svc_aap`, and set `snclone_become: false` + `snclone_use_sudo: true` in `group_vars/all.yml`.

### SA-SNCL-20
**Required MariaDB privilege missing on `svc_aap`.**
- **Cause:** `SHOW GRANTS FOR CURRENT_USER()` on PROD or DEV lacks one or more required privileges (`SELECT`, `SHOW VIEW`, `TRIGGER` on PROD; `ALL PRIVILEGES` on DEV).
- **Fix:** Run **ServiceNow clone - set up access** as admin (Check first, then Run) or apply the SQL in `docs/SERVICENOW_CLONE_ACCESS.md`.

### SA-SNCL-21
**Extra or overly broad MariaDB privilege detected on `svc_aap`.**
- **Cause:** `SHOW GRANTS` includes `LOCK TABLES`, `EVENT`, `PROCESS`, `WITH GRANT OPTION`, global privileges on `*.*` other than `USAGE`, privileges on another schema, write privileges on PROD, or an unescaped `_` wildcard in the database name (e.g. `` `servicenow_dev`.* `` instead of `` `servicenow\_dev`.* ``).
- **Fix:** Run **ServiceNow clone - set up access** as admin to revoke extra privileges and re-apply exact least-privilege grants with escaped underscores.

### SA-SNCL-22
**MariaDB server version is not `10.6.x`.**
- **Cause:** `SELECT VERSION()` on PROD or DEV does not match `snclone_expected_mariadb_prefix` (`10.6.`).
- **Fix:** Verify the container runs MariaDB `10.6.x` (or update `snclone_expected_mariadb_prefix` in `group_vars/all.yml` if intentional).

### SA-SNCL-23
**Required MariaDB client or dump binary missing inside container.**
- **Cause:** Configured `snclone_mariadb_client_bin` (`mariadb`/`mysql`) or `snclone_mariadb_dump_bin` (`mariadb-dump`/`mysqldump`) is invalid or unavailable inside the PROD or DEV container.
- **Fix:** Use a MariaDB `10.6` container image with the standard client and dump binaries and match `snclone_mariadb_client_bin` / `snclone_mariadb_dump_bin`.

### SA-SNCL-24
**Host backup directory write check failed.**
- **Cause:** `svc_aap` on the host cannot write and unlink `0600` files in `snclone_backup_host_dir`.
- **Fix:** Verify host ownership/permissions on `snclone_backup_host_dir` for `svc_aap` (Section 4 of `docs/SERVICENOW_CLONE_ACCESS.md`).

### SA-SNCL-25
**Workflow approval gate refused stage execution.**
- **Cause:** A destructive or service stage (`04 stop DEV`, `07 drop/create`, `08 restore`, `10 re-import`, `11 apply props`, `12 resets`, `13 SSO`, `14 SAML`, `15 start DEV`) was launched standalone (without `awx_workflow_job_id` or `awx_job_id`), without `snclone_workflow_template_id` matching the exact numeric `workflow_job_template` ID from the AAP API (never matched by display name), without the **Red Hat Ansible Automation Platform** credential, without an explicit `ok` gate result, or before its preceding approval node identifier in THAT workflow job was approved (`status` `successful`/`approved`, not timed out).
- **Fix:** Set `snclone_workflow_template_id` in `group_vars/all.yml` to the exact numeric AAP `workflow_job_template` ID of **ServiceNow - clone PROD to DEV**, launch that workflow, attach the **Red Hat Ansible Automation Platform** credential, and approve the preceding approval node in that workflow job. Check mode is exempt (prints planned action only).

### SA-SNCL-26
**DEV snapshot refused or not taken (ServiceNow clone - snapshot DEV).**
- **Cause:** `snclone_snapshot_kind` is not `pre`/`post`; the run ID is missing or invalid or the run has no preflight marker; `snclone_dev_vm_name` is empty or has a wildcard; it names no VM or more than one VM in vCenter; the VM's guest host name (VMware Tools) is known and is not `snclone_dev_host` (short name or FQDN, any case); the VM already has a snapshot `snclone-<run>-pre`/`-post`; vCenter did not answer; or vCenter did not take the snapshot. Nothing was taken, and the workflow stops before anything on DEV is stopped or dropped.
- **Fix:** Set `snclone_dev_vm_name` in `group_vars/all.yml` to the DEV database VM's exact vCenter name (the VM of `snclone_dev_host`), attach the **VMware vCenter** credential to **ServiceNow clone - snapshot DEV**, and launch the workflow (01 preflight starts the run). A snapshot of that name already there: check it in vCenter, delete it when it is old, or start a new run with an empty Run ID.

---

## Diagnostic SQL Queries (Generic Reference)

Run read-only inside the DEV MariaDB container against your DEV database (`servicenow_dev` placeholder):

### Table count and largest tables
```sql
SELECT COUNT(*) AS table_count
FROM information_schema.tables
WHERE table_schema = 'servicenow_dev'
  AND table_type = 'BASE TABLE';

SELECT table_name,
       table_rows,
       ROUND((data_length + index_length) / 1024 / 1024, 2) AS size_mb
FROM information_schema.tables
WHERE table_schema = 'servicenow_dev'
ORDER BY size_mb DESC
LIMIT 20;
```

### SSO Identity Provider check and manual activation (if needed)
```sql
USE servicenow_dev;

SELECT sys_id, sys_class_name, name, active
FROM sso_properties
WHERE active = 1;

-- If the intended DEV IdP is inactive, activate it explicitly by sys_id:
-- UPDATE sso_properties SET active = 1 WHERE sys_id = '<desired_dev_idp_sys_id>';

SELECT name, sys_id, value
FROM sys_properties
WHERE name = 'glide.authenticate.sso.redirect.idp';
```

### SAML Keystore certificate bindings check
```sql
USE servicenow_dev;

SELECT name, sys_id, value
FROM sys_properties
WHERE name IN (
  'glide.authenticate.sso.saml2.encryption.keystore',
  'glide.authenticate.sso.saml2.keystore'
);

SELECT sys_id, name, type
FROM sys_certificate
WHERE name = '<desired_cert_name>'
  AND type = '<cert_type>';

-- If a keystore binding must be repaired explicitly:
-- UPDATE sys_properties
--    SET value = '<desired_cert_sys_id>'
--  WHERE name IN (
--    'glide.authenticate.sso.saml2.encryption.keystore',
--    'glide.authenticate.sso.saml2.keystore'
--  );
```
