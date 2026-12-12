# Class site build

Use this list for 1.170.0 with ACT off. Keep the site isolated and schedules paused through step 11.
All names, marks, addresses and tags below are examples. Use the approved values for your site.

## 0. Pack both loads

**On the unclass build box**, keep the original **AAP - bundle for air-gap** intact. It carries the AAP backup,
matching offline installer, older EEs, collections and restore guide. Treat it as sensitive. Clear it through
the approved transfer process. Keep restore escrow separate. Never put working credentials in the new kit.

Fetch the release tag. Build fresh execution environments (EEs) per [EXECUTION_ENVIRONMENT.md](EXECUTION_ENVIRONMENT.md).
Check each with ee-check. Use the all-in-one build with poppler-utils. Refresh cached tags first.
Run from the checkout with Git, Bash, Python 3, GNU tools, Podman and configured Galaxy and Hub access.

```bash
bash scripts/class-kit-build.sh --tag v1.170.0 --out /tmp \
  --ee-all localhost/site-ee-all:1 \
  --ee-windows localhost/site-ee-windows:1 \
  --ee-network localhost/site-ee-network:1
```

Add `--dry-run` to preview. Local images win. Missing tags are pulled. Use `--db-image` for another report DB.
For a local mirror see `--help`. Offline, use `--no-collections` and confirm the EEs or class Hub supply all dependencies.
The builder uses collections/requirements.yml when present, otherwise `ee/all-in-one/requirements.yml`.

**Expect** one site-automation-class-kit-1.170.0 directory. Check KIT-INDEX.txt for images and sizes.
Carry the entire directory, an independently authenticated copy of SHA256SUMS and a trusted loader.
Also arrange class DNS, time, CA, PKI, RPMs, Git, Hub, AD, TLS files and a Keycloak server with the STIG Manager realm
and its client scopes. Keycloak is external. **If short**, fix the source or tag and rebuild in a fresh directory.

## 1. Verify and load

**On the class side**, compare SHA256SUMS to the trusted copy first. From the kit root, use the trusted
`scripts/airgap-kit-load.sh` (shown at its repo path). Use the AAP installer account on AAP and root on the
STIG Manager host for system containers. Each user has a separate image store.

```bash
bash repo/scripts/airgap-kit-load.sh --kit "$PWD" --verify-only
bash repo/scripts/airgap-kit-load.sh --kit "$PWD"
```

**Expect** PASS twice and the loaded image count to match the index. **On SA-KIT errors**, stop, check
[AIRGAP_READINESS.md](AIRGAP_READINESS.md) and replace damaged media. Never regenerate hashes on receipt.

## 2. Restore AAP and replace site data

**On the AAP host**, follow [AAP_BACKUP_RESTORE_RUNBOOK.md](AAP_BACKUP_RESTORE_RUNBOOK.md) steps 1-6.
Verify the old bundle separately. Install offline, map hosts, restore, rerun install and add the execution node.
Keep outbound access blocked during restore. Disable schedules, notifications and automatic sync before opening access.
Use escrow only for recovery. Repeat step 1 if old images overwrote tags. Use this kit for the project and EEs.

Work through **Variables to change on the new site** in that runbook. Check off the following groups.

- Enclave, marking, inventory groups, AAP and Hub URLs, EEs, local image names and pull switches.
- Portal network, proxy, backups, reports, inventory, TLS chain, key, CA, CRL and port. Set AD groups, card matching, LDAP bases and DCs.
- Internal PKI bundle, trust, DNS and time. Replace SMTP, report recipients, web paths, DB and share settings.
- STIG Manager, SolarWinds, vCenter, ONTAP, ServiceNow, site map and coordinates. Leave unused integrations disconnected.
- ACT off, backup path, expected mount and source, installer path, template owner and contact.

**In AAP Credentials**, inventory every restored object, including local additions. Replace all accounts,
keys, passwords, tokens, certificates and endpoints with class-issued ones. Remove unused bindings and secrets.
Recreate these as used, checking the schemas in `aap/credential_types/`. Finish DB and API entries in steps 7-8.

- Platform admin and service logins, AAP setup, reader and portal OAuth, SCM Git, Vault, Hub and Galaxy tokens, registry pull and host login, backup and notification credentials.
- Machine SSH and sudo, Windows WinRM, network CLI and enable, LDAP Bind Account, AD inventory, IdM inventory, TLS certificate, keystore password.
- SMTP relay, Teams webhook, Windows file share, Report website, Report database writer and reader, STIG Manager database and API reader and writer, MariaDB monitor, SQL Server certificate inventory.
- VMware vCenter, vCenter SSO test account, Horizon API, NetApp ONTAP read and write, Cisco UCS Manager, PAN-OS API, network config Git, SolarWinds read and manage, Tenable.sc API.
- ServiceNow API, node stats login, clone PROD and DEV database logins and both DB admin logins. Remove ACT model and GenAI beta keys.

**Expect** class-only logins and healthy platform services. **If recovery fails**, follow the runbook's SA-AAPRS code.
Do not start jobs with restored unclass secrets.

## 3. Replace the whole project

**On class Git**, start with an empty working folder. Copy the contents of repo/ including dotfiles into its root.
The kit includes all tracked files from the tag except `.site-local` and logo images.
Never copy repo/ over an existing site's tree. It carries default settings files.

**In AAP, Projects**, edit **site-automation**. Select Git, class URL, branch and class Source Control credential.
For a manual project, stage the same tree under the controller's configured projects directory on every controller,
choose Manual and select that folder. Prefer class Git for containerized AAP. See [SETUP_AAP.md](SETUP_AAP.md).
**Expect** playbooks at the project root under playbooks/. **If absent**, remove any extra repo/ nesting and check permissions.

## 4. Set the site defaults

**In the class project**, edit the shipped `playbooks/group_vars/all.yml`. Merge in the values from
[docs/examples/class-site-all.yml](examples/class-site-all.yml) and preserve the other defaults.
Review the other `playbooks/group_vars/*.yml` files. Replace placeholders and keep `site_act_enabled: false` and all pulls off.

Copy the entire `inventories/example/` directory to `inventories/site/` as the starting class inventory.
Edit `inventories/site/hosts.yml` and review the copied group variables.
Populate aap_hosts, site_portal, stigman, stigman_db, win_dc and domain_controllers as needed. Remove sample hosts.

Mount the same reports share at `/srv/reports` on the portal and execution nodes. Expose that path to isolated jobs in AAP Job settings. Match the network to the STIG Manager proxy. Verify AD group membership and designate an admin. Keep secrets in AAP.
Publish to class Git, Sync the project and sync inventory sources. For Manual refresh the staged copy.
**Expect** a green sync at the new class revision. **If settings differ**, check inventory, surveys and template
Variables for overrides. Clear old model URLs and keys.

## 5. Register the EEs

**As the AAP installer user**, tag and push the three loaded images to class Hub. For example, repeat for windows and network.

```bash
podman tag localhost/site-ee-all:1 hub.corp.example.mil/site-ee-all:1
podman push hub.corp.example.mil/site-ee-all:1
```

**In AAP, Execution Environments**, set All-in-one EE, Windows EE and Network EE to those URLs with class registry credentials.
Set the project default to All-in-one EE. Use **AAP - set execution environment** for restored templates.
Import carried collections into class Hub per restore step 5. On the STIG host tag the loaded all-in-one image
to match portal_image too. **Expect** all three images available on execution nodes. **If pulls fail**, check
Hub CA trust, tags and access. For local-only nodes preload each store and select Never pull.

## 6. Run AAP - set up job templates

**In AAP**, run **AAP - set up credentials** for changed bindings. Create the setup job if missing with
`playbooks/aap_templates_setup.yml`, project site-automation, Site hosts, no Limit and only the organization admin
AAP credential. Start its Variables from `aap/extra_vars/aap_templates_setup.yml`. Set organization, project,
inventory, EE map and `aap_templates_credentials`. Set `aap_templates_only: []` for all. Check first, then Run.
**Expect** created or matched templates and workflows. **If skipped**, fix missing mappings and repeat after step 8.
Review differences before matching credentials and EEs. Remove stale bindings by hand.

## 7. Start the report database

**As root on STIG Manager**, follow [AIRGAP_PORTAL_QUICKSTART.md](AIRGAP_PORTAL_QUICKSTART.md) steps 1c-3.
Tag MySQL as localhost/mysql:8.4. Allow only execution node IPs on 3309. From repo/ run

```bash
AAP_SOURCES="192.0.2.21 192.0.2.22" bash tools/report-db-setup.sh
```

**In AAP**, create Report database and Report database (reader) for site_reports on port 3309.
Merge report_db and report_db_reader into the setup map. Check SHOW GRANTS for each account.

- report_writer on site_reports.* needs SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, CREATE VIEW and SHOW VIEW. report_reader needs SELECT and SHOW VIEW.
- For Demands, grant the portal DB login SELECT, INSERT, UPDATE, CREATE and ALTER on demands and demand_tap_revisions, demand_messages, demand_attachments, demand_decisions, demand_sn_snapshots, demand_user_reads and demand_sync_meta.
- On demand_activity allow SELECT, INSERT, CREATE and ALTER only. On demand_act_reviews allow SELECT, CREATE, INSERT, UPDATE and DELETE. On demand_act_decisions allow SELECT, CREATE, INSERT and DELETE. Include both review tables for Demands even with ACT off.
- For [Ask ACT](PORTAL_ASK_ACT.md), grant SELECT, CREATE and INSERT on `ask_act_log` and SELECT, CREATE, INSERT and UPDATE on `ask_act_history` to the portal database login.
- For Zero Trust, add SELECT, INSERT, UPDATE and CREATE on zta_items, zta_technology_owners and zta_item_notes. On zta_audit_log allow SELECT, INSERT and CREATE only.
- For VM watch mail state, precreate vm_watch_email_state and add INSERT and UPDATE to the reader per [REPORT_DATABASE.md](REPORT_DATABASE.md).

**Expect** report-db active and a working reader. **If writes fail**, check source IP and actual portal login.
See [PORTAL_DEMANDS.md](PORTAL_DEMANDS.md) and [PORTAL_ZERO_TRUST.md](PORTAL_ZERO_TRUST.md) before enabling those tabs.

## 8. Give STIG Manager its API clients

**On the STIG Manager host**, confirm the stack is live. For a new stack configure the external realm,
TLS and DB credentials, run **STIG Manager - deploy (dry run)** then **STIG Manager - deploy** first.
As the Keycloak container owner on a private terminal, use the actual container and trusted HTTPS endpoints.
Log in with the realm administrator. The example uses a master realm administrator. End the admin session afterward.

```bash
podman exec -it keycloak /opt/keycloak/bin/kcadm.sh config credentials \
  --server http://localhost:8080 --realm master --user admin
opts=(--container keycloak --realm stigman
  --keycloak-url https://keycloak.corp.example.mil
  --api-url https://stigman.corp.example.mil/api)
bash scripts/stigman-api-client.sh "${opts[@]}" --dry-run
bash scripts/stigman-api-client.sh "${opts[@]}"
bash scripts/stigman-api-client.sh "${opts[@]}" --read-only --client-id site-automation-reader
```

Use dedicated IDs. Never redirect, record or log output. Enter each token_url, client_id and client_secret
directly into AAP type **STIG Manager API**. Map the reader to stigman_api and writer to stigman_api_writer.
Use the writer on import only when automatic writes are approved. Reruns keep secrets unless you pass
`--rotate-secret`. Update AAP immediately after rotation.

**In STIG Manager**, open each collection's Manage page, Grants, Add user. Select the user name the script prints (usually `site-automation`).
Grant Manage on staging and every route destination, Full elsewhere it reads. Give the reader Full where needed.
See [CKL_IMPORT.md](CKL_IMPORT.md), Grants, per collection. Run both commands again with `--check`.
**Expect** token OK and the right collections and roles. **If missing**, check realm scopes, token audience,
CA trust and grants. Repeat step 6 with both mappings.

## 9. Deploy the portal

**In AAP**, follow quick start steps 3 and 5-7. Give svc_site_portal Read on Site hosts and its own Write token.
Attach **AAP - site portal**, Machine with sudo, LDAP Bind Account for AD groups and Report database (reader) to check and deploy.
Check the proxy serves the shared reports folder at /reports/ per [SITE_PORTAL.md](SITE_PORTAL.md).
Run **AAP - set up portal actions** with the portal user, inventory and credential map. Add workflow gates for manual workflows.
Limit **Site portal - check**, **Site portal - deploy**, then **Site portal - check** to the STIG host.
**Expect** card login at https://stigman.corp.example.mil/portal/ and no ACT actions. **If blocked**, fix the first
SA-PORTAL code, check LDAP and nginx network, and follow quick start 6b for manual proxy changes.

## 10. Run Site - readiness check

**In AAP**, attach Machine and limit the job to the portal host. Repeat on execution hosts with their own image lists.
**Expect** green image, collection, DNS, time, CA and AD checks. **If red**, use the matching code in
[AIRGAP_READINESS.md](AIRGAP_READINESS.md), correct the host or EE and repeat.

## 11. Prove the site

**In AAP**, run **AAP - template variables audit**, **AAP - health check**, **STIG Manager - health**
and **Health check** on one test Linux host for the last job. Run **Windows health check** on one test Windows host.
From the portal open a report and confirm the site marking, current data and expected permissions.
**Expect** class URLs only, authenticated STIG reads and fresh reports. **If anything fails**, keep schedules
off and correct the credential, grant or target. Complete restore runbook step 9 before releasing workloads.
