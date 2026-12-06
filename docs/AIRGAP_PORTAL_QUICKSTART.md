# Air-gap quick start: the report database and the site portal

On an air-gapped STIG Manager server, for site-automation 1.159.1 or later. The PDF is
`guides/Site-Automation-Airgap-Portal-Quickstart.pdf`.

What you end up with:

- **The report database** runs in its own container, `report-db`, on port 3309. Only the AAP execution nodes can
  reach it. STIG Manager's own database is not touched. The engine can be MySQL 8.4 (the default), MySQL 8.0 or
  MariaDB 10.5 or newer.
- **The site portal** runs as the container `site-portal-app` on STIG Manager's podman network, behind STIG Manager's
  nginx at `/portal/`. Card login (mTLS) stays with that nginx. The portal publishes no port.

The names below are placeholders: `hub.corp.example.mil` (your automation hub), `stigman.corp.example.mil` (the STIG
Manager server), `192.0.2.x` (addresses) and *Site hosts* (your AAP inventory). Use your own.

## The nginx question: can the job do it?

| STIG Manager's nginx container mounts | What *Site portal - deploy* does |
|---|---|
| a config folder | **Way A, automatic.** It backs up the config, writes `site-portal.inc` and adds one include line above `location /`. Then it runs `nginx -t`, reloads, and checks that STIG Manager still answers. On any failure it puts the backup back. |
| a single file (STIG Manager's own deploy job mounts one) | **Way C, by hand.** It does not touch nginx. It writes the lines to `/etc/site-portal/nginx-portal.conf` and prints the file and the line number to paste them at (step 6b). |

You do not have to choose. With `portal_proxy_mode: auto`, the *Check* run in step 5 says which way the deploy will take.
If *STIG Manager - deploy* rewrites nginx later, run *Site portal - deploy* again (with Way C, paste the lines again).

## The steps

| # | Where | What |
|---|---|---|
| 1 | connected side, then the server | Bring in two images: the database (1a) and your EE `site-ee-all` |
| 2 | server, as root | The report database: `tools/report-db-setup.sh` |
| 2b | AAP | The credential type *Report database*, then two credentials: writer and reader |
| 3a | AAP, by hand | The user `svc_site_portal`, a Write token, and the credential *AAP - site portal* |
| 3b | AAP job | *AAP - set up job templates*, with the templates-only line |
| 3c | AAP job | *AAP - set up credentials*: *AAP - site portal* on the two portal templates |
| 3d | AAP job | *AAP - set up portal actions*: Check first, then Run |
| 4 | inventory | Put the STIG Manager server in the group `site_portal`. It must reach AAP on port 443. |
| 5 | AAP job | *Site portal - check*: it changes nothing, ends with `FAILURES (0)` and says Way A or Way C |
| 6 | AAP job | *Site portal - deploy*: Job type Check, then Run. With Way C, do step 6b next. |
| 7 | AAP job | *Site portal - check* again: it must end with `FAILURES (0)` |
| 8 | browser | Open `https://stigman.corp.example.mil/portal/` with your card. Your name shows in the header. |

## 1. The images

### 1a. Pick the database engine

Use the official images only. Red Hat's (sclorg) images, such as `rhel9/mariadb-105`, are not supported. The script
stops with `SA-REPORTDB-01` before it changes anything. MySQL 8.0 must be 8.0.13 or newer.

| Engine | Upstream image | Name on the server (`IMAGE=`) |
|---|---|---|
| MySQL 8.4 (the default) | `docker.io/library/mysql:8.4` | `localhost/mysql:8.4` (the default, no `IMAGE=` needed) |
| MySQL 8.0 (8.0.13 or newer) | `docker.io/library/mysql:8.0` | `localhost/mysql:8.0` |
| MariaDB 10.5 or newer | `docker.io/library/mariadb:10.11` (or any tag from 10.5) | `localhost/mariadb:10.11` |

### 1b. On a machine that can get the images

The example uses MySQL 8.4. For another engine, use its upstream image from 1a.

```bash
mkdir -p /tmp/site-kit && cd /tmp/site-kit
podman pull docker.io/library/mysql:8.4
podman save -o mysql-8.4.tar docker.io/library/mysql:8.4
podman pull hub.corp.example.mil/site-ee-all:1
podman save -o site-ee-all.tar hub.corp.example.mil/site-ee-all:1
sha256sum *.tar > SHA256SUMS
```

Carry `/tmp/site-kit` to the STIG Manager server the way your enclave allows. If the server can reach your hub, leave
out `site-ee-all.tar` and pull the EE there instead.

### 1c. On the STIG Manager server, as root

```bash
cd /tmp/site-kit && sha256sum -c SHA256SUMS
podman load -i site-ee-all.tar
podman load -i mysql-8.4.tar
podman tag docker.io/library/mysql:8.4 localhost/mysql:8.4
```

For another engine, load its own tar file and tag it with its own name:

```bash
podman tag docker.io/library/mysql:8.0 localhost/mysql:8.0
podman tag docker.io/library/mariadb:10.11 localhost/mariadb:10.11
```

Or use the kit loader, `scripts/airgap-kit-load.sh`. Run the `podman tag` line afterwards.

```bash
bash scripts/airgap-kit-load.sh --kit /tmp/site-kit --expect-image hub.corp.example.mil/site-ee-all:1
```

Check that both images are there, and that podman is 4.4 or later:

```bash
podman images --format '{{.Repository}}:{{.Tag}}' | grep -E 'mysql|mariadb|site-ee-all'
podman --version
```

## 2. The report database

On the STIG Manager server, as root, run `tools/report-db-setup.sh` from the repository. `AAP_SOURCES` lists the AAP
execution nodes: only they may reach port 3309.

```bash
# MySQL 8.4 (the default)
AAP_SOURCES="192.0.2.21 192.0.2.22" bash report-db-setup.sh
# MySQL 8.0
IMAGE=localhost/mysql:8.0 AAP_SOURCES="192.0.2.21 192.0.2.22" bash report-db-setup.sh
# MariaDB 10.5 or newer
IMAGE=localhost/mariadb:10.11 AAP_SOURCES="192.0.2.21 192.0.2.22" bash report-db-setup.sh
```

- The script finds the engine from the image's name or labels, and prints the engine and version. If you renamed a
  MariaDB image, add `ENGINE=mariadb`.
- It is safe to run again: each step checks first. At the end it prints the values for AAP's credential.
- The passwords are in `/root/report-db.env`, readable by root only.
- On MariaDB the script sets up collation `utf8mb4_unicode_ci` and logins with `mysql_native_password`. See
  [REPORT_DATABASE.md](REPORT_DATABASE.md), *On MariaDB, or MySQL 8.0*.

Check it:

```bash
systemctl status report-db --no-pager
podman ps --filter name=report-db
firewall-cmd --list-rich-rules | grep 3309
```

After any later reload of firewalld, run `podman network reload --all`.

### 2b. In AAP, once

1. If the credential type *Report database* is not there yet, create it from
   `aap/credential_types/report_database.yml`.
2. Create two credentials of that type. Both use the STIG Manager server, port 3309, database `site_reports` and TLS off:
   - *Report database*: user `report_writer`;
   - *Report database (reader)*: user `report_reader`.
3. In the Variables of *AAP - set up job templates*, add two entries to your existing `aap_templates_credentials` map.
   Do not replace the map. The entries are `report_db: Report database` and
   `report_db_reader: Report database (reader)`.
4. To turn on the ticket insights' history, set `servicenow_insights_db: true`.

## 3. AAP

Each block below is one line for the template's Variables. Change the names to yours.

**3a. By hand, once:**

1. Create the user `svc_site_portal` (a normal user, not an admin).
2. Log in as that user and create a token with scope Write.
3. Create a credential of type *Red Hat Ansible Automation Platform*, named *AAP - site portal*, with that token and no
   password.
4. Give `svc_site_portal` Read on *Site hosts*.

**3b. *AAP - set up job templates*:**

```json
{"aap_templates_only": ["Site portal - check", "Site portal - deploy", "AAP - set up portal actions"]}
```

**3c. *AAP - set up credentials*:**

```json
{"aap_credential_attach": {"AAP - site portal": ["Site portal - deploy", "Site portal - check"]}, "aap_credential_replace_same_type": true}
```

A later run of *AAP - set up job templates* keeps *AAP - site portal* on both templates (its output says *kept*).

**3d. *AAP - set up portal actions*:**

```json
{"portal_setup_project": "site-automation", "portal_setup_inventories": {"default": "Site hosts"}, "portal_setup_credentials": {"machine": "Linux machine", "aap": "AAP reader", "stigman_api": "STIG Manager API"}, "portal_setup_portal_user": "svc_site_portal"}
```

## 5-7. Check, deploy, check

Use the same Variables for *Site portal - check* and *Site portal - deploy*:

```json
{"portal_proxy_mode": "auto", "portal_network": "stigman", "portal_image": "hub.corp.example.mil/site-ee-all:1", "portal_pull_images": false, "portal_reports_dir": "/srv/reports", "portal_inventory": "Site hosts", "portal_approvers": ["DOE.JANE.Q.1234567890"], "portal_admins": ["DOE.JANE.Q.1234567890"], "portal_public_url": "https://stigman.corp.example.mil/portal/"}
```

| Setting | What it is |
|---|---|
| `portal_network` | The podman network of STIG Manager's nginx (`podman ps --format '{{.Names}} {{.Networks}}'`) |
| `portal_reports_dir` | The folder on that server that the report jobs write their pages to |
| `portal_approvers` | The card names (CNs) that may approve |
| `portal_admins` | The card names (CNs) that may open **Admin** (or `portal_admin_groups`: AD groups). Set at least one: the page's Access and the shared Operations groups are changed there, and nobody is admin without it. Admin alone runs nothing: give run rights on **Admin -> Access** or with `portal_run_groups` |
| `portal_proxy_mode` | `auto` (Way A when it can, else Way C; Way B, the portal's own nginx, only with its image and certificates: [SITE_PORTAL.md](SITE_PORTAL.md)), `include` (Way A only) or `manual` (Way C only) |

Limit: the STIG Manager server. Credentials: Machine (ssh and sudo), *AAP - site portal* and
*Report database (reader)*.

### 6b. Way C: nginx by hand

As root on the STIG Manager server. `<nginx>` is the nginx container and `<file>` is its config file on the host.

```bash
podman ps --format '{{.Names}}  {{.Networks}}  {{.Ports}}'
podman inspect <nginx> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'
cp <file> <file>.before-portal
```

1. Open `<file>`. Paste `/etc/site-portal/nginx-portal.conf` inside the `server { }` block, just above `location / {`.
   The deploy prints the line number.
   - vim: `:set backupcopy=yes`, then `:r /etc/site-portal/nginx-portal.conf`.
   - nano: `Ctrl+R`.
2. Check that the container sees the change. This must print `1`:
   `podman exec <nginx> grep -c 'location /portal/' <path in the container>`
3. Test and reload: `podman exec <nginx> nginx -t && podman exec <nginx> nginx -s reload`.
4. Run *Site portal - check*. It must end with `FAILURES (0)`.

To undo: `cp <file>.before-portal <file>`, then test and reload as in 3.

## If something stops

- Every stop prints a code with its fix, for example `SA-PORTAL-16` or `SA-KIT-03`. [SITE_PORTAL.md](SITE_PORTAL.md) and
  [AIRGAP_READINESS.md](AIRGAP_READINESS.md) list them all.
- A missing image: `SA-PORTAL-03`, or step 2 of the database script. Nothing was changed. Load the image as in step 1.
- To undo the portal with Way A: the job rolls itself back on a failure and keeps a `.bak` copy of the config. With
  Way C: see 6b.
