# AAP credential types for this repository

Create each one in AAP: **Automation Execution → Infrastructure → Credential Types → Create
credential type**, paste the `inputs` block into **Input configuration** and the `injectors` block
into **Injector configuration**. Then create one credential of each type per environment
(dev/test/prod) under **Credentials**.

| File | Credential type name | Used by |
|---|---|---|
| `stigman_database.yml` | STIG Manager database | `playbooks/stigman_deploy.yml` (and later backups) |
| `tls_certificate.yml` | TLS certificate | `playbooks/stigman_deploy.yml` (nginx), certificate rotation |
| `registry_login.yml` | Container registry login (hosts) | image pulls on hosts (Docker Hub rate limits, private repos) |
| `act_model_key.yml` | ACT model key | every ACT playbook, and any runbook run with `use_act=true` (GenAI.mil and Ask Sage keys) |
| `act_genai_beta_key.yml` | ACT GenAI beta key | the same, with `site_act_provider: genai-beta` |
| `teams_webhook.yml` | Teams webhook | every playbook's Teams report |
| `servicenow_api.yml` | ServiceNow API | `servicenow_tickets.yml`, `servicenow_health.yml`, `servicenow_test_ticket.yml`, `servicenow_war.yml` (the weekly activity report), `servicenow_insights.yml` (the ticket insights) |
| `servicenow_node_stats_login.yml` | ServiceNow node stats login | `servicenow_health.yml` with `servicenow_node_stats_auth: form` (nodes that show stats.do only in a logged-in session) - a dedicated local account that may only read stats.do - optional |
| `mariadb_monitor.yml` | MariaDB monitor | `database_health.yml`, `health_check.yml` and `troubleshoot.yml` (the MariaDB / MySQL check) - needed for a database in a container and usually for MySQL; optional for MariaDB on the host (root via socket). Account and grants: `docs/MARIADB.md` |
| `servicenow_clone_prod_db.yml` | ServiceNow clone PROD database | `servicenow_clone_setup_access.yml` ONLY - read-only PROD MariaDB account (`svc_aap`) written into `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owner `mysql`) inside the PROD container; routine clone stages run as `-u mysql` using that in-container file directly and do not need this credential attached (`docs/SERVICENOW_CLONE_ACCESS.md`) |
| `servicenow_clone_dev_db.yml` | ServiceNow clone DEV database | `servicenow_clone_setup_access.yml` ONLY - DEV-schema-scoped MariaDB account (`svc_aap`) written into `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owner `mysql`) inside the DEV container; routine clone stages run as `-u mysql` using that in-container file directly and do not need this credential attached (`docs/SERVICENOW_CLONE_ACCESS.md`) |
| `servicenow_clone_prod_admin_db.yml` | ServiceNow clone PROD DB admin | `servicenow_clone_setup_access.yml` ONLY (separate PROD admin account for one-time/repair setup of `svc_aap` on PROD; never attached to routine clone stages, never reused for DEV) - optional when an admin runs with `snclone_setup_become: true` and container `root@localhost` `unix_socket` (`docs/SERVICENOW_CLONE_ACCESS.md`) |
| `servicenow_clone_dev_admin_db.yml` | ServiceNow clone DEV DB admin | `servicenow_clone_setup_access.yml` ONLY (separate DEV admin account for one-time/repair setup of `svc_aap` on DEV; never attached to routine clone stages, never reused for PROD) - optional when an admin runs with `snclone_setup_become: true` and container `root@localhost` `unix_socket` (`docs/SERVICENOW_CLONE_ACCESS.md`) |
| `stigman_api.yml` | STIG Manager API | `poam_status.yml` STIG Manager cross-check - optional |
| `windows_share.yml` | Windows file share | the STIG drift report and STIG recheck with `check_stig_evaluate_answers` on a share: Evaluate-STIG's answer files read over SMB (read only) and copied to each Linux host (`docs/STIG_DRIFT.md`); `linux_sw_inventory.yml` with `sw_inventory_share`: its files written there (Modify on the folder, `docs/LINUX_SW_INVENTORY.md`) - optional |
| `keystore_password.yml` | Keystore password | `health_check.yml` / `cert_report.yml` for a PKCS12 keystore - optional |
| `smtp_relay.yml` | SMTP relay | any job that emails a report (`report_email_to`; the VMware jobs, `docs/VMWARE.md`) - only when the mail relay needs a login |
| `report_web.yml` | Report website | any report job with `report_web_host` (the pages written on a Windows server over WinRM: its user name and password; without it, the template's Machine credential) or `report_web_dest: https://...` (an upload with HTTP PUT that needs a login: a token or a user name and password) (`docs/WEB_REPORTS.md`) |
| `netapp_ontap.yml` | NetApp ONTAP | `ontap_health_report.yml` - a read-only account on the clusters (`docs/NETAPP.md`) |
| `solarwinds.yml` | SolarWinds (read-only) | `solarwinds_snapshot.yml` (the snapshot in the report database) and `site_portal_deploy.yml` (AD and wall health) - a read-only Orion web console account |
| `aria_operations.yml` | Aria Operations | `vm_aria_import.yml` - a read-only Aria Operations account (inventory and statistics) for VM history; HTTPS host, optional PEM CA path and authentication source (`docs/VMWARE.md#vm-history-from-aria-operations`) - optional |
| `solarwinds_manage.yml` | SolarWinds (manage nodes) | `win_restart_schedule.yml` - an Orion account that may manage nodes: each server's node unmanaged for the restart window (it ends by itself); its own variables, so the read-only one is never used for a write (`docs/WINDOWS.md`) - optional |
| `cisco_ucs_manager.yml` | Cisco UCS Manager | `ucs_inventory_report.yml` - a read-only UCS Manager account on the domains (`docs/UCS.md`) |
| `cert_inventory_sql.yml` | SQL Server (certificate inventory) | the certificate reports with `cert_inventory_sql: true` - a login that adds and updates the inventory table (`docs/CERT_INVENTORY.md`) - optional |
| `report_database.yml` | Report database | `servicenow_insights.yml` with `servicenow_insights_db: true` - the report database's writer account, report_writer (`docs/REPORT_DATABASE.md`) - optional; `solarwinds_snapshot.yml` (the writer, required) |
| `vcenter_sso_test.yml` | vCenter SSO test account | `vm_health_report.yml`, `vm_outage_watch.yml`: a domain account that logs in to vCenter each run (single sign-on works) - optional |
| `horizon_api.yml` | Horizon API | every `horizon_*.yml` job - an AD account with a Horizon administrator role (`docs/HORIZON.md`) |
| `tenable_sc_api.yml` | Tenable.sc API | `tenable_scan.yml` - a Tenable.sc user's API keys (or user name and password) that may create and launch scans (`docs/TENABLE.md`) |
| `panos_api.yml` | Palo Alto PAN-OS API | `net_config_backup.yml`, `net_config_load.yml` on Palo Alto firewalls - an API key, or a username and password (`docs/NETWORK_CONFIG.md`) |
| `idm_inventory.yml` | IdM inventory | the inventory source `inventories/idm/idm.yml` (attach it to the source, not to templates) - a plain IdM user that reads the hosts and host groups (`docs/IDM_INVENTORY.md`) |
| `net_config_git.yml` | Network config git repository | `net_config_backup.yml` and a restore with `net_config_store: git` - an SSH deploy key, or a username and token, for the private repository the configurations are kept in |

A job template can have one Machine credential plus one credential of each custom type, so the
health check can carry Machine + MariaDB monitor + Keystore password + ACT model key at once.

Every type injects **environment variables or files**, never extra variables: a secret in an
extra variable is just another play variable that any `debug` task can print, while an
environment variable or file must be read on purpose (`lookup('ansible.builtin.env', ...)`).

**SolarWinds - unmanage / re-manage hosts** uses the **SolarWinds (manage nodes)** credential for all SWIS calls.
