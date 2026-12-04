# ServiceNow Clone Access Guide (`svc_aap` on Linux and MariaDB 10.6)

Step-by-step setup for the least-privilege service account (`svc_aap`) on both MariaDB 10.6 database VMs and the separate DEV ServiceNow front-end VM so **ServiceNow - clone PROD to DEV** never hits Linux, Podman, backup share, or MariaDB permission errors while keeping every sudoers rule and DB grant strictly bounded.

All examples use public placeholders (`SITEA`, `corp.example.mil`, `192.0.2.x`, `servicenow_prod`, `servicenow_dev`, `mariadb`, `servicenow-dev.service`). Replace them with your site's names in your private inventory and `group_vars/all.yml`.

---

## Architecture Summary

| Layer | Account | Scope | Configured by |
|---|---|---|---|
| **PROD DB VM** | `svc_aap` (no password login, SSH key only) | Locked-down `/etc/sudoers.d/svc_aap`: **only** exact `podman inspect --format ... <ctr>` and `podman exec -i -u mysql <ctr> mariadb *` / `mariadb-dump *` (non-root container user `snclone_container_client_user`, default `mysql`; no container-root client exec, no `podman cp`, no `-u 0`, no shell, no `systemctl`) | Linux admin (Sections 1-3 below) |
| **DEV DB VM** | `svc_aap` (no password login, SSH key only) | Same 3 exact `podman` rules (DB clients run as `-u mysql`, never container root), **plus** the ONE exact rule `podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh` (stays container root: DEV only, admin-copied script — only an admin running `set up access` can change it; no other shell/args, no `podman cp`, no `-u 0`, no `systemctl`) | Linux admin (Sections 1-3 below) |
| **DEV Front-End App VM (`snclone_dev_app_hosts`)** | `svc_aap` (no password login, SSH key only) | Locked-down `/etc/sudoers.d/svc_aap`: **only** `systemctl stop\|start\|is-active <exact unit>` (separate VM; DB VMs get no `systemctl` rule) | Linux admin (Sections 1-2 below) |
| **Shared NFS backup directory** | `svc_aap` (host writes `0600` dumps, exports, markers, lock) | Writable by `svc_aap` on the host (`snclone_backup_host_dir`); dumps and exports stream to host `0600` files owned by `svc_aap` | Linux admin (Section 4 below) |
| **In-container client option file & DEV property script** | `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owner `mysql` / `snclone_container_client_user`) and DEV `/root/.snclone/sys_prop_script.sh` (dir `0700`, file `0700`, `root:root`) | Written **inside** each MariaDB container by admin-run **ServiceNow clone - set up access** (temp files created via `mktemp`/`O_EXCL\|O_CREAT`, `0600`, in root-only `/root/.snclone/tmp`; DEV property script copied with `O_NOFOLLOW` + root-only stat checks); `svc_aap` cannot write either path from the host | Admin running **ServiceNow clone - set up access** (Section 7) |
| **PROD MariaDB 10.6** | `'svc_aap'@'localhost'` | Read-only on `` `servicenow\_prod`.* `` (`SELECT, SHOW VIEW, TRIGGER`, or `SELECT, SHOW VIEW` with `snclone_dump_skip_triggers: true`); no `LOCK TABLES`, no `EVENT`, no global privileges, no `GRANT OPTION` | Admin running **ServiceNow clone - set up access** or SQL in Section 5 |
| **DEV MariaDB 10.6** | `'svc_aap'@'localhost'` | `ALL PRIVILEGES` on `` `servicenow\_dev`.* `` only (covers `DROP`/`CREATE DATABASE` for that schema); no global privileges, no `GRANT OPTION` | Admin running **ServiceNow clone - set up access** or SQL in Section 6 |

**Security boundary (plain statement):** see **What `svc_aap` Can Still Do** below for the exact accepted residual risks inside the container and on PROD/DEV. Keep the MariaDB container **unprivileged**, **SELinux enforcing**, with **no host sockets or host devices mounted**, and never grant `podman cp`, `podman exec -u 0`, or any shell rule to `svc_aap`.

---

## 1. Linux Service Account (`svc_aap`) on Both DB VMs and DEV Front-End App VM

Run on **PROD DB VM** (`sndb-prod01.corp.example.mil`), **DEV DB VM** (`sndb-dev01.corp.example.mil`), and the separate **DEV ServiceNow front-end app VM** (`snapp-dev01.corp.example.mil`):

```bash
# Create svc_aap with a login shell for SSH/Ansible and lock password authentication
sudo useradd -r -m -s /bin/bash -c "AAP ServiceNow clone service account" svc_aap
sudo passwd -l svc_aap

# Install the SSH public key matching the AAP Machine credential
sudo install -d -m 0700 -o svc_aap -g svc_aap /home/svc_aap/.ssh
sudo tee /home/svc_aap/.ssh/authorized_keys >/dev/null <<'EOF'
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExamplePublicKeyPlaceholderOnly svc_aap@aap.corp.example.mil
EOF
sudo chown svc_aap:svc_aap /home/svc_aap/.ssh/authorized_keys
sudo chmod 0600 /home/svc_aap/.ssh/authorized_keys
sudo restorecon -Rv /home/svc_aap/.ssh
```

Verify password login is locked (`L` or `LK` in column 2):

```bash
sudo passwd -S svc_aap
```

---

## 2. Locked-Down Sudoers Drop-In (`/etc/sudoers.d/svc_aap`)

No sudoers rule may read or write arbitrary host files, inspect arbitrary container fields (such as `{{.Config.Env}}`), launch a shell inside the container, or run `podman exec -u 0`.

- **No `podman cp` rules:** `podman cp` as root can overwrite or read arbitrary host files; it is never used and **ServiceNow clone - check access** fails (`SA-SNCL-19`) if any `podman cp` rule is present.
- **Exact `podman inspect` format string only:** no `--format *` wildcard.
- **Fixed DB client binaries as non-root container user only:** `podman exec -i -u mysql <ctr> mariadb *` and `podman exec -i -u mysql <ctr> mariadb-dump *` (controlled by `snclone_container_client_user`, default `mysql`; or `mysql` / `mysqldump` binaries if your container uses those names). Client rules **never** run as container root (`-u 0`, `-u root`, or omitting `-u mysql` is refused by `check access` with `SA-SNCL-19`), preventing `svc_aap` from authenticating to MariaDB as `root@localhost` over the Unix socket. Never grant arbitrary `sh` or `bash`.
- **DEV property script (DEV DB VM only — stays container root):** one exact rule `/usr/bin/podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh` with no trailing wildcard or extra arguments — *runs the copied script as container root - only an admin (set up access) can change it* (DEV only, admin-copied script). Never add this rule to PROD DB VM.
- **`systemctl` on DEV front-end app VMs only:** ServiceNow runs on separate front-end VM(s) (`snclone_dev_app_hosts`). Neither PROD DB VM nor DEV DB VM gets any `systemctl` rule.

### PROD DB VM (`sndb-prod01.corp.example.mil`)

Install this exact 3-command drop-in on the PROD MariaDB container VM (replace `mariadb` with your exact container name or `mysql` with `snclone_container_client_user` if different):

```bash
sudo tee /etc/sudoers.d/svc_aap >/dev/null <<'EOF'
Defaults:svc_aap !requiretty
svc_aap ALL=(root) NOPASSWD: \
  /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb, \
  /usr/bin/podman exec -i -u mysql mariadb mariadb *, \
  /usr/bin/podman exec -i -u mysql mariadb mariadb-dump *
EOF
sudo chown root:root /etc/sudoers.d/svc_aap
sudo chmod 0440 /etc/sudoers.d/svc_aap
sudo visudo -cf /etc/sudoers.d/svc_aap
```

### DEV DB VM (`sndb-dev01.corp.example.mil`)

Install the same 3 commands (DB clients run as `-u mysql`, never container root) plus **one exact rule** for the site `sys_properties` script copied into `/root/.snclone/sys_prop_script.sh` inside the DEV container (replace `mariadb` with your exact container name if different; no trailing `*`):

> **Note:** `/usr/bin/podman exec -i mariadb /bin/sh /root/.snclone/sys_prop_script.sh` **stays container root (DEV only, admin-copied script)** — it **runs the copied script as container root - only an admin (set up access) can change it**.

```bash
sudo tee /etc/sudoers.d/svc_aap >/dev/null <<'EOF'
Defaults:svc_aap !requiretty
svc_aap ALL=(root) NOPASSWD: \
  /usr/bin/podman inspect --format {{.State.Status}}|{{.Id}}|{{.ImageName}} mariadb, \
  /usr/bin/podman exec -i -u mysql mariadb mariadb *, \
  /usr/bin/podman exec -i -u mysql mariadb mariadb-dump *, \
  /usr/bin/podman exec -i mariadb /bin/sh /root/.snclone/sys_prop_script.sh
EOF
sudo chown root:root /etc/sudoers.d/svc_aap
sudo chmod 0440 /etc/sudoers.d/svc_aap
sudo visudo -cf /etc/sudoers.d/svc_aap
```

*(If your site leaves `snclone_property_script_source` empty, the 4th rule is optional and stage 11 skips with manual instructions. If your container image provides `mysql` / `mysqldump` instead of `mariadb` / `mariadb-dump`, use those exact binary names in the two DB client `exec -i` lines and set `snclone_mariadb_client_bin: "mysql"` and `snclone_mariadb_dump_bin: "mysqldump"` in `group_vars/all.yml`.)*

### DEV ServiceNow Front-End App VM (`snapp-dev01.corp.example.mil`)

ServiceNow's systemd unit runs on separate DEV front-end VM(s) listed in `snclone_dev_app_hosts` (not stopped for backup, stopped for restore and clone-down). Grant **only** `stop`, `start`, and `is-active` for the exact ServiceNow unit(s) — no `podman` rules:

```bash
sudo tee /etc/sudoers.d/svc_aap >/dev/null <<'EOF'
Defaults:svc_aap !requiretty
svc_aap ALL=(root) NOPASSWD: \
  /usr/bin/systemctl stop servicenow-dev.service, \
  /usr/bin/systemctl start servicenow-dev.service, \
  /usr/bin/systemctl is-active servicenow-dev.service
EOF
sudo chown root:root /etc/sudoers.d/svc_aap
sudo chmod 0440 /etc/sudoers.d/svc_aap
sudo visudo -cf /etc/sudoers.d/svc_aap
```

### Verify Sudoers Rules as `svc_aap`

```bash
sudo -u svc_aap sudo -n -l
sudo -u svc_aap sudo -n /usr/bin/podman inspect --format '{{.State.Status}}|{{.Id}}|{{.ImageName}}' mariadb
# Confirm forbidden commands are refused (each must exit non-zero):
sudo -u svc_aap sudo -n /usr/bin/id && echo "UNEXPECTEDLY ALLOWED" || echo "REFUSED (expected)"
sudo -u svc_aap sudo -n /usr/bin/podman inspect --format '{{.Config.Env}}' mariadb && echo "UNEXPECTEDLY ALLOWED" || echo "REFUSED (expected)"
sudo -u svc_aap sudo -n /usr/bin/podman exec -i mariadb sh -c id && echo "UNEXPECTEDLY ALLOWED" || echo "REFUSED (expected)"
```

---

## 3. Ansible Settings for Locked-Down `svc_aap` Sudoers

When `/etc/sudoers.d/svc_aap` allows only the exact `podman` and `systemctl` rules above, Ansible cannot wrap Python modules in `sudo /bin/sh` (`become: true`). Set `snclone_become: false` and `snclone_use_sudo: true` in `playbooks/group_vars/all.yml` so routine clone stages run over SSH as `svc_aap` and prefix only the allowed `podman` and `systemctl` binaries with `sudo -n`:

```yaml
snclone_service_user: "svc_aap"
snclone_db_client_host: "localhost"
snclone_container_client_user: "mysql"
snclone_workflow_template_id: 7   # numeric AAP workflow_job_template ID of "ServiceNow - clone PROD to DEV"
snclone_become: false
snclone_use_sudo: true
snclone_check_sudo: true
snclone_podman_bin: "/usr/bin/podman"
snclone_systemctl_bin: "/usr/bin/systemctl"
snclone_mariadb_client_bin: "mariadb"
snclone_mariadb_dump_bin: "mariadb-dump"
```

**Note on `ServiceNow clone - set up access`:** That one-time/repair job is run by a **database/Linux admin** (not by `svc_aap`) using an admin Machine credential and separate PROD/DEV DB admin credentials. It defaults to `snclone_setup_become: true` so an admin may use `become: true` (and optional container `unix_socket` root if desired); `svc_aap` never receives `-u 0` or `become: true`.

---

## 4. Shared NFS Backup Directory Ownership and In-Container Credentials

All dumps, exports, markers, per-run lock files (`.snclone.lock`), and error logs are written **on the host** by `svc_aap` under `snclone_backup_host_dir` (`/mnt/nfs_share/mariadb_backup`) with `umask 077` (directories `0700`, files `0600`). Dump and restore bytes stream over `podman exec -i` stdout/stdin; the container **never** reads or writes `/backup`, so standard NFS `root_squash` works without modification.

### How Credentials Live Inside Each Container (Never on Shared NFS)

1. An admin runs **ServiceNow clone - set up access** once (or after password rotation). Using its admin Podman access, it creates temp files with `mktemp` (`O_EXCL|O_CREAT`, `0600`) inside root-only `/root/.snclone/tmp` and installs `/etc/snclone/svc_aap.cnf` (dir `/etc/snclone` mode `0700`, file mode `0600`, owner `mysql` / `snclone_container_client_user`, containing `user`, `password`, and the container's local Unix `socket`) **inside** the PROD container (with PROD `svc_aap` credentials only) and **inside** the DEV container (with DEV `svc_aap` credentials only), verifies ownership/modes, and tests `podman exec -i -u mysql <ctr> mariadb --defaults-file=/etc/snclone/svc_aap.cnf -e 'SELECT 1'`.
2. Every routine clone stage runs `podman exec -i -u mysql <ctr> mariadb --defaults-file=/etc/snclone/svc_aap.cnf ...` (configurable per side via `snclone_prod_client_cnf` / `snclone_dev_client_cnf` and `snclone_container_client_user`). Running as `-u mysql` prevents `svc_aap` from using container `root` `unix_socket` logins, and `--defaults-file` ensures container `/root/.my.cnf` never overrides `svc_aap`.
3. PROD credentials never touch shared NFS, never appear in argv/env of routine jobs, cannot be written by `svc_aap` on the host, and cannot be read from the DEV VM.
4. Routine clone templates do **not** need the AAP `ServiceNow clone PROD/DEV database` credentials attached — only **ServiceNow clone - set up access** needs them.

### Backup Share Setup

Ensure `svc_aap` owns or has full write access on `snclone_backup_host_dir` on both PROD and DEV DB VMs (keep NFS `root_squash` enabled; the container does not access the backup mount):

```bash
BACKUP_DIR="/mnt/nfs_share/mariadb_backup"
sudo install -d -m 0750 -o svc_aap -g svc_aap "$BACKUP_DIR"
```

Verify `svc_aap` host write/delete access and in-container non-root (`-u mysql`) client login after running **ServiceNow clone - set up access**:

```bash
sudo -u svc_aap bash -c 'umask 077; printf "ok\n" > /mnt/nfs_share/mariadb_backup/.probe_host && rm -f /mnt/nfs_share/mariadb_backup/.probe_host' && echo "host backup write OK"
sudo -u svc_aap sudo -n /usr/bin/podman exec -i -u mysql mariadb mariadb --defaults-file=/etc/snclone/svc_aap.cnf -e "SELECT 1" && echo "in-container client cnf OK"
# Confirm container-root DB login is refused for -u mysql:
sudo -u svc_aap sudo -n /usr/bin/podman exec -i -u mysql mariadb mariadb -u root -e "SELECT 1" && echo "UNEXPECTEDLY ALLOWED" || echo "REFUSED (expected)"
```

---

## 5. MariaDB 10.6 Account on PROD (Read-Only)

### How the Job Connects

Every stage in `roles/servicenow_clone` runs `mariadb` and `mariadb-dump` via `podman exec -i` with `--defaults-file` containing `user`, `password`, and local Unix `socket` (no `host=` line, ignoring `/root/.my.cnf`). Without `host=`, the MariaDB client connects over the container's **local Unix socket**, so MariaDB authenticates the session strictly as **`'svc_aap'@'localhost'`**.

### PROD SQL (Manual Equivalent of `ServiceNow clone - set up access`)

```sql
CREATE USER IF NOT EXISTS 'svc_aap'@'localhost'
  IDENTIFIED BY '<STRONG_PROD_PASSWORD>';

GRANT SELECT, SHOW VIEW, TRIGGER
  ON `servicenow\_prod`.*
  TO 'svc_aap'@'localhost';

FLUSH PRIVILEGES;
SHOW GRANTS FOR 'svc_aap'@'localhost';
```

### Why Exactly `SELECT, SHOW VIEW, TRIGGER` (and Optional `snclone_dump_skip_triggers: true`)

- **`SELECT` + `SHOW VIEW`:** reads table rows and view definitions.
- **`TRIGGER`:** required on MariaDB 10.6 to dump trigger definitions cleanly with `mariadb-dump` (`--triggers` is enabled by default). Because MariaDB's `TRIGGER` privilege also permits creating/dropping triggers, a DBA may instead grant **`SELECT, SHOW VIEW` only** and set `snclone_dump_skip_triggers: true` in `group_vars/all.yml` (dumps with `--skip-triggers`; trade-off: DEV receives PROD triggers only if restored from a full dump with triggers enabled).
- **No `LOCK TABLES`:** the clone uses `--single-transaction` (consistent InnoDB snapshot without locking PROD writers).
- **No `EVENT`:** database events are not dumped (`--events` is not passed).
- **No global `PROCESS`:** the clone passes `--no-tablespaces`, avoiding `INFORMATION_SCHEMA.FILES`.

**ServiceNow clone - check access** flags `LOCK TABLES`, `EVENT`, `PROCESS`, write privileges, `GRANT OPTION`, or unescaped `_` wildcards on PROD as `SA-SNCL-21` (and flags `TRIGGER` as extra when `snclone_dump_skip_triggers: true`).

---

## 6. MariaDB 10.6 Account on DEV (Single-Schema Full Control)

### DEV SQL (Manual Equivalent of `ServiceNow clone - set up access`)

```sql
CREATE USER IF NOT EXISTS 'svc_aap'@'localhost'
  IDENTIFIED BY '<STRONG_DEV_PASSWORD>';

GRANT ALL PRIVILEGES
  ON `servicenow\_dev`.*
  TO 'svc_aap'@'localhost';

FLUSH PRIVILEGES;
SHOW GRANTS FOR 'svc_aap'@'localhost';
```

### Why One Schema-Level Grant Covers `DROP DATABASE` and `CREATE DATABASE`

In MariaDB 10.6, `ALL PRIVILEGES ON \`servicenow\_dev\`.*` includes `DROP` and `CREATE` scoped strictly to that schema name — **no** global `*.*` privilege and **no** `WITH GRANT OPTION` are needed.

### Why Underscores (`_`) Must Be Escaped as `\_`

In MariaDB `GRANT ... ON \`pattern\`.*`, the database name is a **SQL `LIKE` pattern** where `_` matches any single character. Always escape `_` as `\_` (`` `servicenow\_prod`.* ``, `` `servicenow\_dev`.* ``). **ServiceNow clone - check access** fails (`SA-SNCL-21`) on any unescaped `_` wildcard.

---

## 7. Automated Setup and Verification in AAP

### Step A: Create Credentials (Never Put Passwords in `group_vars`)

Create the custom credential types from `aap/credential_types/` in **Automation Execution -> Infrastructure -> Credential Types**:

| Credential type file | Credential type name | Holds | Attached to |
|---|---|---|---|
| `aap/credential_types/servicenow_clone_prod_db.yml` | **ServiceNow clone PROD database** | `svc_aap` + PROD password (`SNCLONE_PROD_USER`, `SNCLONE_PROD_PASSWORD`) | **ONLY** `ServiceNow clone - set up access` (writes `/etc/snclone/svc_aap.cnf` dir `0700` file `0600` owned by `mysql` inside PROD container; routine clone stages do not need it) |
| `aap/credential_types/servicenow_clone_dev_db.yml` | **ServiceNow clone DEV database** | `svc_aap` + DEV password (`SNCLONE_DEV_USER`, `SNCLONE_DEV_PASSWORD`) | **ONLY** `ServiceNow clone - set up access` (writes `/etc/snclone/svc_aap.cnf` dir `0700` file `0600` owned by `mysql` inside DEV container; routine clone stages do not need it) |
| `aap/credential_types/servicenow_clone_prod_admin_db.yml` | **ServiceNow clone PROD DB admin** | Separate PROD MariaDB admin (`SNCLONE_ADMIN_PROD_USER`, `SNCLONE_ADMIN_PROD_PASSWORD`) | **ONLY** `ServiceNow clone - set up access` (never routine clone stages, never reused for DEV) |
| `aap/credential_types/servicenow_clone_dev_admin_db.yml` | **ServiceNow clone DEV DB admin** | Separate DEV MariaDB admin (`SNCLONE_ADMIN_DEV_USER`, `SNCLONE_ADMIN_DEV_PASSWORD`) | **ONLY** `ServiceNow clone - set up access` (never routine clone stages, never reused for PROD) |

Routine clone templates (`check access`, `01 preflight`, `02 PROD dump`, `05`-`15`) need **only** the `svc_aap` Linux **Machine** credential — plus a **Red Hat Ansible Automation Platform** credential (read-only API access to read workflow job nodes) on the approval-gated stages (`04`, `07`, `08`, `10`, `11`, `12`, `13`, `14`, `15`) and `snclone_workflow_template_id` set to the exact numeric AAP `workflow_job_template` ID of **ServiceNow - clone PROD to DEV** so each stage verifies its preceding approval node strictly within THAT workflow job and `workflow_job_template` ID — never by display name (`SA-SNCL-25`).

**ServiceNow clone - snapshot DEV** (1.157.0, workflow steps 2a and 8a) runs on the AAP side: attach a **VMware vCenter** credential (an account that may take snapshots of the DEV database VM: *Virtual machine > Snapshot management > Create snapshot*; it never needs PROD) plus the `svc_aap` **Machine** credential (it reads the run's preflight marker on the DEV DB host). Set `snclone_dev_vm_name` to the DEV database VM's exact name in vCenter.

### Step B: Create Templates and Workflow

Run **AAP - set up job templates** with:

```yaml
aap_templates_only:
  - "ServiceNow clone - *"
  - "ServiceNow - clone PROD to DEV"
```

### Step C: Run `ServiceNow clone - set up access` (One-Time / Repair, Admin-Run)

1. Attach an **admin Machine credential** (with `become: true`), **ServiceNow clone PROD database**, **ServiceNow clone DEV database**, **ServiceNow clone PROD DB admin**, and **ServiceNow clone DEV DB admin** (separate admin credential per side; never shared).
2. Before touching either database, the job probes both sides read-only and proves **PROD != DEV** (`container_id`, `@@hostname`, and `server_uuid` all differ); if not proven distinct, it stops immediately with `SA-SNCL-01` and changes nothing.
3. Launch in **Check** mode first: prints redacted `SHOW GRANTS`, exact SQL it would run (`'<redacted>'` for passwords), and the SHA-256 of `snclone_property_script_source` (if configured) without making changes.
4. Launch in **Run** mode: creates/updates `svc_aap@localhost` on PROD (`SELECT, SHOW VIEW, TRIGGER`, or `SELECT, SHOW VIEW` when `snclone_dump_skip_triggers: true`) and DEV (`ALL PRIVILEGES` on escaped schema), revokes extras, queries `mysql.global_priv` and reports any DB accounts authenticating by `unix_socket` / `ed25519+unix_socket` for OS users `root` and `mysql` (or `snclone_container_client_user`), writes `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owned by `snclone_container_client_user`, default `mysql`, using `mktemp`/`O_EXCL|O_CREAT` `0600` temp files in root-only `/root/.snclone/tmp`) inside each container, verifies modes/ownership + `-u mysql` `SELECT 1`, and when `snclone_property_script_source` is set opens the source with `O_NOFOLLOW` + root-only non-writable stat checks (refusing symlinks or sources/ancestors not owned by root or writable by group/others/`svc_aap`), hashes the exact copied bytes, copies it into the DEV container at `/root/.snclone/sys_prop_script.sh` (dir `0700`, file `0700`, owner `root`), writes `/root/.snclone/sys_prop_script.sha256` (`0600`, `root`), verifies permissions + SHA-256, and reports the SHA-256 in the job output (`svc_aap` can never write `/root/.snclone`).
5. This job manages **MariaDB accounts, in-container `/etc/snclone/svc_aap.cnf`, and the optional DEV `/root/.snclone/sys_prop_script.sh` only** — it does **not** touch Linux users, SSH keys, `/etc/sudoers.d/svc_aap`, or host backup directory permissions.

### Step D: Run `ServiceNow clone - check access` (Read-Only, `svc_aap`)

**ServiceNow clone - check access** is the **first node** of **ServiceNow - clone PROD to DEV** (before stage 01 preflight) and can also be run standalone at any time. It verifies:

1. SSH connectivity to PROD DB, DEV DB, and separate DEV front-end app host(s) (and refuses if a DB VM is listed in `snclone_dev_app_hosts`)
2. Sudoers rules via `sudo -n -l` parse:
   - PROD DB VM: required exact `podman inspect` + `podman exec -i -u mysql <ctr> mariadb|mariadb-dump` allowed with `NOPASSWD`; forbidden container-root client exec (missing `-u mysql`, `-u 0`, `-u root`), `podman cp`, shells (`sh`/`bash`), property script rule, wildcard `inspect --format *`, `systemctl`, other containers, `ALL` refused
   - DEV DB VM: the same 3 exact DB rules (`-u mysql`), plus (when `snclone_property_script_source` is set) the ONE exact rule `/usr/bin/podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh` (stays container root: DEV only, admin-copied script; no wildcards or extra arguments); arbitrary shells, other script paths, root client exec, `podman cp`, `-u 0`, `systemctl`, `ALL` refused
   - DEV front-end app VMs: required `systemctl stop|start|is-active <exact unit>` allowed with `NOPASSWD`; forbidden `podman`, shells, other units, `ALL` refused
3. `podman inspect` shows both MariaDB containers running
4. In-container option file (`snclone_prod_client_cnf` / `snclone_dev_client_cnf`, default `/etc/snclone/svc_aap.cnf`) exists and authenticates `svc_aap` as `-u mysql` via `mariadb --defaults-file=... -e 'SELECT 1'` (ignoring container `/root/.my.cnf`; dir `0700` / file `0600` ownership by `mysql` is verified by the admin setup job)
5. **Container client-user socket warning:** probes whether `'mysql'@'localhost'` (or `snclone_container_client_user`) can log in via Unix socket with any MariaDB privileges beyond `USAGE` and emits a **WARNING** if so (because that would let `svc_aap` act as that DB account)
6. `SHOW GRANTS` matches exact least-privilege grants (`SELECT, SHOW VIEW, TRIGGER` on PROD, or `SELECT, SHOW VIEW` when `snclone_dump_skip_triggers: true`; `ALL PRIVILEGES` on DEV escaped schema; flags `LOCK TABLES`, `EVENT`, `PROCESS`, `GRANT OPTION`, global `*.*`, extra DBs, unescaped `_`)
7. MariaDB server version is `10.6.x` on both
8. `mariadb`/`mysql` and `mariadb-dump`/`mysqldump` are present inside both containers
9. Shared backup directory is writable (`0600`) from the host by `svc_aap` (probe unlinked on exit)
10. **DEV property script note (verification at set-up time only):** `check access` **never executes** `/root/.snclone/sys_prop_script.sh` and `svc_aap` is intentionally given no read/hash sudoers rule for `/root/.snclone`. Therefore `check access` verifies the exact DEV DB VM sudoers rule only; the in-container `0700 root` permissions and SHA-256 of `/root/.snclone/sys_prop_script.sh` are verified at set-up time by admin-run **ServiceNow clone - set up access** (re-run `set up access` after updating `snclone_property_script_source` or recreating the DEV container).

---

## What `svc_aap` Can Still Do

These residual capabilities and race windows are accepted by design and documented plainly so operators harden the container host and runbook accordingly:

1. **Interactive `mariadb` client OS commands (as non-root `mysql`) and the DEV property script inside the container:** the `mariadb` client allows `system` / `\!` commands inside the container as the non-root container client user (`snclone_container_client_user`, default `mysql` — **never** container root, so `root@localhost` socket login is refused), and on DEV only the exact rule `/usr/bin/podman exec -i <ctr> /bin/sh /root/.snclone/sys_prop_script.sh` stays container root (DEV only, admin-copied script — only an admin running `set up access` can change it). **Mitigation:** run the MariaDB container **unprivileged**, keep **SELinux enforcing** on the VM, mount **no host sockets or host devices** into the container, keep no privileged Unix socket login on `'mysql'@'localhost'`, keep `/root/.snclone` `0700 root` inside the container, and validate every emitted SQL line against the strict backslash-free `UPDATE sys_properties` allow-list.
2. **`TRIGGER` privilege on PROD:** `mariadb-dump` requires `TRIGGER` on MariaDB 10.6 to read trigger definitions, and MariaDB's `TRIGGER` privilege also permits creating or dropping triggers on PROD. **Optional hardening:** a DBA can instead grant **`SELECT, SHOW VIEW` only** on PROD and set `snclone_dump_skip_triggers: true` in `group_vars/all.yml`. `mariadb-dump` then runs with `--skip-triggers`. **Trade-off:** DEV receives PROD triggers only if restored from a full dump with triggers enabled.
3. **Container replacement between identity check and write:** every write stage checks the container ID, `@@hostname`, `server_uuid`, host, and exact-case DB name before executing, then invokes `podman exec -i -u mysql <container_name>`. Replacing or renaming the container during the brief window between the check and the write is prevented in normal operations by the per-run `O_EXCL` lock (`.snclone.lock`) and stopped DEV front-end units, making container replacement an operator action. **Rule:** never run two clones at once and never replace or recreate a MariaDB container while a clone run is active.
4. **DB writer committing to a keep table between export and DROP while DEV front ends are stopped:**
   - A DB writer committing to a keep table between a table's stage 05 dump and its post-dump fingerprint could match the fingerprint without being captured in the SQL export (mitigated by stopping DEV front-end units before export and avoiding manual DB writes during a clone).
   - A DB writer committing to a keep table in the sub-second window between stage 07's pre-DROP live keep-table compare and `DROP DATABASE` is not caught by the pre-DROP compare (which catches all earlier writes); keep manual DB writers off DEV until the clone finishes.

---

## 8. Optional: Remote TCP Access (Not Used by Clone Jobs)

`roles/servicenow_clone` supports **container-exec only** (`podman exec -i -u mysql` + `'svc_aap'@'localhost'`), streaming dump/restore bytes locally on the DB host without pushing large databases across the AAP execution node or exposing TCP port `3306`.

---

## 9. Optional: MariaDB `unix_socket` Authentication (Not Used by Routine Clone Jobs)

Inside a Podman container, MariaDB checks `SO_PEERCRED` against the container's UID/username. Routine clone stages run as non-root `snclone_container_client_user` (default `mysql`) and authenticate `'svc_aap'@'localhost'` using `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owned by `mysql`) written by the admin setup job — so `svc_aap` cannot use container `root@localhost` `unix_socket` authentication. **ServiceNow clone - set up access** lists all `mysql.global_priv` accounts authenticating by `unix_socket` / `ed25519+unix_socket` for OS users `root` and `mysql`, and **ServiceNow clone - check access** warns if `'mysql'@'localhost'` (or `snclone_container_client_user`) has a Unix socket login with privileges. Only an admin running the one-time **ServiceNow clone - set up access** job with `snclone_setup_become: true` may optionally use container `root` `unix_socket`; `svc_aap` never receives `-u 0`.

---

## 10. Troubleshooting

### `ERROR 1045 (28000): Access denied for user 'svc_aap'@'localhost'`
- **Meaning:** Wrong password, missing user, or stale `/etc/snclone/svc_aap.cnf` inside the container.
- **Fix:** Run **ServiceNow clone - set up access** as an admin with the current **ServiceNow clone PROD/DEV database** AAP credentials to update both MariaDB and `/etc/snclone/svc_aap.cnf`.

### `ERROR 1142 (42000)` or `ERROR 1044 (42000): command denied / Access denied to database`
- **Meaning:** Missing privilege (`SELECT`, `SHOW VIEW`, `TRIGGER` on PROD — or `SELECT, SHOW VIEW` with `snclone_dump_skip_triggers: true`; `ALL PRIVILEGES` on DEV), or wrong database name / missing `\_` escape.
- **Fix:** Run **ServiceNow clone - set up access** to restore exact grants on `` `<db_escaped>`.* ``.

### `sudo: a password is required` or `Sorry, user svc_aap is not allowed to execute ...`
- **Meaning:** `/etc/sudoers.d/svc_aap` is missing, has a syntax error, uses a different binary path or container/unit name, omits `-u mysql`, or `snclone_become: true` was left on.
- **Fix:** Validate with `sudo visudo -cf /etc/sudoers.d/svc_aap`, check `sudo -u svc_aap sudo -n -l`, and set `snclone_become: false` + `snclone_use_sudo: true` in `group_vars/all.yml`.

### In-container option file missing or unreadable (`SA-SNCL-09`)
- **Meaning:** `snclone_prod_client_cnf` / `snclone_dev_client_cnf` (default `/etc/snclone/svc_aap.cnf`) does not exist inside the container, was lost after recreating the container image, is not owned by `snclone_container_client_user` (dir `0700`, file `0600`), or failed `SELECT 1` authentication.
- **Fix:** Run **ServiceNow clone - set up access** as an admin to write `/etc/snclone/svc_aap.cnf` (dir `0700`, file `0600`, owned by `mysql`) inside each container and verify `SELECT 1`.

### Coded Access & Gate Checks (`SA-SNCL-19` through `SA-SNCL-25`)

| Code | Meaning | Fix |
|---|---|---|
| `SA-SNCL-19` | `sudo -n -l` failed, required exact `podman inspect` / `podman exec -i -u mysql <ctr> mariadb\|mariadb-dump` / DEV `/bin/sh /root/.snclone/sys_prop_script.sh` (when configured) or DEV app `systemctl stop\|start\|is-active` rule missing, a DB VM appeared in `snclone_dev_app_hosts`, or a forbidden rule (container-root client exec missing `-u mysql`, `podman cp`, `-u 0`, `-u root`, arbitrary shell or extra args, wildcard `inspect --format *`, `systemctl` on DB VM, `ALL`) is allowed | Install/fix `/etc/sudoers.d/svc_aap` (Section 2) and check with `visudo -cf` |
| `SA-SNCL-20` | Required MariaDB privilege missing for `svc_aap` on PROD (`SELECT, SHOW VIEW, TRIGGER`, or `SELECT, SHOW VIEW` when `snclone_dump_skip_triggers: true`) or DEV (`ALL PRIVILEGES`) | Run **ServiceNow clone - set up access** as admin |
| `SA-SNCL-21` | Extra or overly broad privilege detected (`LOCK TABLES`, `EVENT`, `PROCESS`, `GRANT OPTION`, global `*.*`, extra DB, `TRIGGER` when `snclone_dump_skip_triggers: true`, or unescaped `_` wildcard) | Run **ServiceNow clone - set up access** as admin to revoke extras and apply exact escaped grants |
| `SA-SNCL-22` | MariaDB server version is not `10.6.x` | Verify the container runs MariaDB `10.6.x` (or update `snclone_expected_mariadb_prefix` if intentional) |
| `SA-SNCL-23` | Configured `mariadb`/`mysql` or `mariadb-dump`/`mysqldump` missing inside container (or invalid binary setting) | Use a MariaDB `10.6` image and match `snclone_mariadb_client_bin` / `snclone_mariadb_dump_bin` |
| `SA-SNCL-24` | Host backup directory (`snclone_backup_host_dir`) is not writable (`0600`) by `svc_aap` | Fix ownership/permissions on `snclone_backup_host_dir` for `svc_aap` (Section 4) |
| `SA-SNCL-25` | Destructive or service stage launched outside workflow (`awx_workflow_job_id`), without `awx_job_id`, without matching `snclone_workflow_template_id` (exact numeric AAP `workflow_job_template` ID — never matched by display name), without an explicit `ok` gate result, or before its preceding approval node identifier in THAT workflow job was approved (`successful`/`approved`, not timed out) | Set `snclone_workflow_template_id`, launch **ServiceNow - clone PROD to DEV**, approve the preceding approval node in that workflow job, and attach the **Red Hat Ansible Automation Platform** credential |
| `SA-SNCL-26` | **ServiceNow clone - snapshot DEV** refused or did not take the DEV snapshot: no `pre`/`post`, no preflight marker for the run, `snclone_dev_vm_name` empty or 0 / more than 1 VM, guest host name not `snclone_dev_host`, snapshot name already there, vCenter not answering | Set `snclone_dev_vm_name`, attach the **VMware vCenter** credential to **ServiceNow clone - snapshot DEV**, launch the workflow (details: `docs/SERVICENOW_CLONE.md#sa-sncl-26`) |
