# The runbooks: what each one checks, and what to do about it

For each runbook: what it answers, its settings (defaults in `roles/<role>/defaults/main.yml`;
change them in your settings files or AAP's Variables boxes, as [VARIABLES.md](VARIABLES.md)
shows), and each finding with what usually fixes it. The `look:` command
printed with a finding is always the first thing to run.

## Linux - join IdM (`playbooks/linux_idm_join.yml`)

[Check and join selected hosts](IDM_JOIN.md). Run verifies the keytab, SSSD, an IdM user and client
configuration. A healthy client stays unchanged. See [settings](VARIABLES_REFERENCE.md#idm_join).

## Health check (`playbooks/health_check.yml`)

Runs the checks you pick on each host: a list of names, or the shortcuts:

- `daily` = disk, mounts, services, performance, time, network, logging, mariadb (the database check: MariaDB or MySQL; `mysql` and `database` also pick it), containers (podman containers, rootful and rootless), sso (can domain users still log in)
- `weekly` = selinux, fapolicyd, auditd, accounts, certs, trust, patching
- `all` = both

A host with a finding at a severity in `site_fail_on` (default: critical and warning) fails. That
is what a workflow reacts to. A template that only emails its report to people: `site_fail_on: []`
keeps the job green ([EMAIL_REPORTS.md](EMAIL_REPORTS.md)). A check that itself breaks becomes a warning finding (`the X check
could not run: ...`, id `<check>:check-error`) and the other checks still run. That finding fails
the host even when `site_fail_on` is `[critical]` (a check that did not run is not a healthy
result); only `site_fail_on: []` never fails. Its ServiceNow incidents from earlier runs stay open: a check that did not
run to its end clears nothing it found before (no "passes again" note, nothing resolved).

**A host that cannot be reached** (switched off, no network, ssh or WinRM refused, its login refused)
does not fail the job. It is listed as `NOT REACHED - <why>` and left out; the other hosts are
checked as usual. It still counts as checked-for, so the ServiceNow step opens its "no result" ticket.
The same goes for the certificate report and renewal, database health, the service watch and
troubleshoot, Linux and Windows. Two cases still fail the job:

- **no host at all is reached**: that is what a wrong or expired machine credential looks like;
- `site_unreachable_fails: true`: a host not reached fails the job, as before.

The ACT and service fixes, the STIG Manager deploy and the Windows connection test always fail for a
host they cannot reach: a workflow must not go on as if it had been fixed. *Patch hosts* leaves a host
it cannot reach **when it starts** out and patches the others (`patch_skip_unreachable`, below).
Since 1.74.0 it also goes on past a host lost later, and its report lists every host it could not patch.

**All settings** of this job, with their defaults: [site_findings](VARIABLES_REFERENCE.md#site_findings).

### disk

| Finding | Means | Usually |
|---|---|---|
| `/var is 96% full` | local filesystem space (`check_disk_warn_pct` 85, `check_disk_crit_pct` 95) | find what grew with the `look:` command: old logs, core dumps, a runaway log file. `journalctl --vacuum-size=500M` for the journal |
| `... has used 97% of its inodes` | too many small files (space may still be free) | usually a directory with millions of small files (session/cache/spool); `look:` finds it |
| `/var will be full in about 3.2 days` | growth-rate forecast from earlier runs (needs a day of history) | same as above, before it becomes an outage |
| `could not read filesystem usage` | `df` failed or timed out | a hung mount; see the mounts check |
| `LVM thin pool rhel/pool data is 92% full` | a thin pool's data (or metadata) is filling: full, every volume in it stops (`check_disk_lvm`) | `lvextend -L +10G rhel/pool` from the volume group's free space (`vgs`); metadata: `lvextend --poolmetadatasize +1G rhel/pool` |
| `LVM snapshot rhel/snap ... is 88% full` / `filled up and is no longer valid` | an old-style snapshot is filling / has filled up and is lost | grow it (`lvextend -L +5G rhel/snap`) or remove it once it is not needed (`lvremove rhel/snap`) |

Per-mount limits: `check_disk_overrides: {/var/log/audit: {warn: 70, crit: 85}}`. A report of every
full filesystem across the hosts that never fails, and the tmp cleanup: [DISK_SPACE.md](DISK_SPACE.md). The forecast
keeps a small history in `/var/lib/site-health/disk-history.json` (the only file the checks write;
a Check-mode run does not write it).

**All settings** of this check, with their defaults: [check_disk](VARIABLES_REFERENCE.md#check_disk).

### mounts

| Finding | Means | Usually |
|---|---|---|
| `/data (xfs) is in /etc/fstab but is not mounted` | it did not mount at boot, or was unmounted | `journalctl -b` for the mount error; a missing disk or LUN; a typo in fstab |
| `/var is mounted READ-ONLY` | the kernel remounted it read-only after disk/filesystem errors | **urgent**: `journalctl -k` for I/O errors; storage team; plan an fsck |
| `network mount /mnt/share does not answer within 5s` | NFS/CIFS server down, network, or a stale handle | check the server and the network; diagnose only (NetApp is vendor-managed) |
| `network mount ... is 96% full` | the share is full | the storage owner |

**All settings** of this check, with their defaults: [check_mounts](VARIABLES_REFERENCE.md#check_mounts).

### services

| Finding | Means | Usually |
|---|---|---|
| `systemd unit X has FAILED` | a unit crashed or exited with an error | `systemctl status X`, `journalctl -u X`; fix the cause, then `systemctl restart X` |
| `required service X is inactive` | a service that must run (`check_services_required` + `_extra`) is stopped | same; find out why it stopped before starting it |
| `required service X is not installed` | the unit does not exist here | remove it from the list for this group, or install it |
| `required service X is disabled` | it will not start after a reboot | `systemctl enable X` |
| `X has restarted 5 times` | a restart loop: it keeps crashing | its log shows the crash |

Per group: `check_services_required_extra: [mariadb]`. To ignore a failed unit:
`check_services_ignore_failed: ['^dnf-makecache']`.

**All settings** of this check, with their defaults: [check_services](VARIABLES_REFERENCE.md#check_services).

### performance

| Finding | Means | Usually |
|---|---|---|
| `15-minute load is 14.2 on 4 CPUs (3.55 per CPU)` | more work than CPUs, for 15 minutes | the top CPU processes are in the finding; a runaway job, or undersized |
| `only 4% of memory is available` | memory is nearly exhausted | the top memory processes are in the finding; a leak, or undersized |
| `63% of swap is in use` | the host is short of memory | as above |
| `CPUs spend 35% of their time waiting for disk` | slow or overloaded storage | `iostat -x` shows which device; storage latency |
| `the hypervisor takes 15% of CPU time (steal)` | the VM host is overcommitted | the virtualization team |
| `the kernel killed processes for lack of memory` | OOM kills in the last 24 h (with the victims) | the victim's memory limit, or the host's memory |
| `27 zombie processes` | a parent process is not reaping its children | restart the parent (`look:` shows it) |

**All settings** of this check, with their defaults: [check_performance](VARIABLES_REFERENCE.md#check_performance).

### time

| Finding | Means | Usually |
|---|---|---|
| `the clock is NOT synchronized` | chrony uses no time source | `chronyc sources -v`: unreachable servers, firewall (UDP 123) |
| `chrony is installed but not answering` | chronyd is not running | `systemctl start chronyd` |
| `the clock is 2.4s ahead of NTP time` | offset above `check_time_offset_warn` | chrony corrects it slowly; very large offsets break Kerberos/AD logins at 5 minutes |

**All settings** of this check, with their defaults: [check_time](VARIABLES_REFERENCE.md#check_time).

### network

| Finding | Means | Usually |
|---|---|---|
| `there is no default route` | the host cannot reach other networks | NetworkManager connection, gateway |
| `this host's own name ... does not resolve` | its FQDN is not in DNS or /etc/hosts | DNS record |
| `ldap.example.mil does not resolve (DNS)` | a name in `check_network_dns_names` fails | `/etc/resolv.conf`, DNS server |
| `LDAP (ldap.example.mil:636) does not answer within 5s` | a TCP port in `check_network_tcp` is unreachable **from this host** | firewall (local or network), the service down, routing |

**All settings** of this check, with their defaults: [check_network](VARIABLES_REFERENCE.md#check_network).

### logging

| Finding | Means | Usually |
|---|---|---|
| `the journal is kept in memory only` | `/var/log/journal` missing: logs vanish at reboot | `mkdir /var/log/journal && systemctl restart systemd-journald` (or `Storage=persistent`) |
| `log server SIEM (...) does not answer` | forwarding target unreachable | network/firewall; the SIEM collector |
| `rsyslog has 850 MB of undelivered messages queued` | the log server has been unreachable for a while | as above; the queue drains once it answers |
| `1203 error messages in the journal` | something complains a lot (top senders listed) | look at the top sender first |

**All settings** of this check, with their defaults: [check_logging](VARIABLES_REFERENCE.md#check_logging).

### sso

**What it means:** can domain users still log in? A Linux host joined to Active Directory or IdM
(sssd, realmd, or winbind for Samba) keeps letting users in from its cache for a while after it loses
the domain - then logins fail, often at night. Hosts joined to no domain are skipped.

| Finding | Severity | What it says | Look / fix |
|---|---|---|---|
| `sso:sssd-down`, `sso:winbind-down` | critical | configured but not running | `systemctl status sssd`; `journalctl -u sssd -n 50`; `sssctl config-check` |
| `sso:offline:<domain>` | critical | sssd reaches none of the domain's servers now | `sssctl domain-status <domain>`; `sssctl domain-status -s <domain>` (the servers it found); DNS SRV records, the firewall to 389/636/88 |
| `sso:keytab` | critical | the host's keytab gets no Kerberos ticket: the computer account was reset, deleted or disabled, or its password changed elsewhere | `klist -k /etc/krb5.keytab`; re-join (`realm leave`, `realm join`) |
| `sso:testjoin:<domain>` | critical | `adcli testjoin` fails | `adcli testjoin -D <domain> -v`; the computer object in AD |
| `sso:user:<user>` | critical | a user in `check_sso_test_users` does not resolve | `getent passwd <user>`; `sssctl user-checks <user>` |
| `sso:went-offline` | warning | sssd went offline `check_sso_offline_warn` times in `check_sso_hours` (online now) | `journalctl -u sssd --since -24h \| grep -i offline`: the servers or the network flap |
| `sso:kdc` | warning | no KDC (domain controller) could be reached, `check_sso_kdc_warn` times | DNS `_kerberos._tcp` SRV records; the `time` check (clock skew breaks Kerberos) |

The keytab test asks a KDC for a ticket with the host's own key into a memory cache: nothing is
written, no login session is made (`check_sso_keytab_test: false` turns it off). Windows servers:
the broken trust with the domain is `network:secure-channel` (the Windows network check).

### selinux

| Finding | Means | Usually |
|---|---|---|
| `SELinux is Permissive, it must be enforcing` | not enforcing (STIG) | `setenforce 1` after checking denials; `SELINUX=enforcing` in `/etc/selinux/config` |
| `/etc/selinux/config says SELINUX=permissive` | a reboot would change the mode | fix the config file |
| `locally added permissive domain(s)` | SELinux only logs for those domains | `semanage permissive -d <domain>` once the policy is right |
| `12 SELinux denial(s) since yesterday - top: nginx (httpd_t) denied read on a file labeled user_home_t` | SELinux blocked something | a wrong label (fix: `restorecon -Rv <path>`), a boolean (`setsebool -P ...`), or a real policy need. `audit2why` says which |
| `SELinux boolean X is off, expected on` | a boolean in `check_selinux_booleans` differs | `setsebool -P X on` |
| `N file(s) under /etc/nginx have the wrong SELinux label` | a dry-run `restorecon` would relabel them (`check_selinux_relabel_paths`) | `restorecon -Rv <path>` |

**All settings** of this check, with their defaults: [check_selinux](VARIABLES_REFERENCE.md#check_selinux).

### fapolicyd

| Finding | Means | Usually |
|---|---|---|
| `fapolicyd is inactive` | application allow-listing is off | `systemctl start fapolicyd`; its log says why it stopped - the [fapolicyd](#fapolicyd-playbooksfapolicydyml) job finds why and fixes it after approval |
| `fapolicyd is in permissive mode` | it logs but blocks nothing | `permissive = 0` in `/etc/fapolicyd/fapolicyd.conf` |
| `N file(s) no longer match the fapolicyd trust database` | files changed outside RPM | `fapolicyd-cli --update`, or re-add the file's trust entry |
| `N fapolicyd denial(s) since yesterday - top: /usr/bin/bash -> /opt/app/tool` | it blocked programs | a legitimate program needs a trust entry (`fapolicyd-cli --file add <path>`), after review |

`check_fapolicyd_required: true` (the example inventory sets it) makes a missing fapolicyd a
finding.
What the denials were and what to do about them, with ACT's analysis, in a report of their own:
[fapolicyd denials](#fapolicyd-denials-playbooksfapolicyd_denialsyml).

**All settings** of this check, with their defaults: [check_fapolicyd](VARIABLES_REFERENCE.md#check_fapolicyd).

### auditd

| Finding | Means | Usually |
|---|---|---|
| `auditd is failed` | nothing is being audited | `systemctl status auditd`; often a full audit log partition |
| `auditing is DISABLED in the kernel` | `auditctl -s` says enabled 0 | `audit=1` on the kernel command line |
| `only 1 audit rule(s) are loaded` | the STIG rules are missing or failed to load | `augenrules --check`, `augenrules --load`; a syntax error in `/etc/audit/rules.d/` |
| `N audit event(s) were LOST` | the kernel backlog overflowed | the job **Linux - auditd tuning** (below, 1.79.13) |
| `the audit backlog_limit is 320, below 8192` | a burst (containers restarting) can stall the host or lose records (`check_auditd_backlog_min`, 0 = off) | the job **Linux - auditd tuning** (below) |
| `the audit log filesystem is 92% full` | auditd may stop, or halt the host, when it fills | rotate/offload; check `space_left_action` |
| `audit records are not forwarded` | au-remote is not active (`check_auditd_remote_required`) | configure audisp-remote |
| `audit volume is 850 MB a day (... events in 24 h, at most N in one hour) - mostly account svc_x (60%), rule key delete (55%), program /usr/bin/python3 (40%)` | more audit records than `check_auditd_volume_warn_mb_day` (200), excluded accounts not counted | what the named account/program does that the named STIG rule records: a job deleting temp files in a loop, an app in a rootless container (its processes keep the user's login ID) |
| `the audit logs on disk reach back only 9.5 h (5 files of 8 MB, then the oldest is deleted)` | with `max_log_file_action = ROTATE` older records are gone (`check_auditd_retention_warn_hours` 24) | bigger `max_log_file` / more `num_logs` in `/etc/audit/auditd.conf`, or fewer records (the finding names who makes them) |
| `auditd dropped records N time(s) ... on the way to its plugins` | the queue to au-remote / the SIEM forwarder was full: the SIEM copy is missing records | fewer records; a larger `q_depth` in `auditd.conf` |
| `audit rule(s) stop recording auid=1234 (someone) altogether` | a `-a never` (or `-a always,exclude`) rule hides an account that is not in `check_auditd_exclude_accounts` | remove the rule, or approve the account (below) |
| `too much to break down by account within 120 s` | very large logs | `aureport` with the `look:` command, or a larger `check_auditd_volume_timeout` |

**How much is audited, and the vulnerability scanner.** The volume, retention and rule findings
come from the audit logs themselves. The breakdown (which account, which STIG rule key, which
program) is read only when the volume or the retention is over its limit, at low priority, and is
always printed in the job output (`Auditd | how much is audited`), with excluded accounts shown
separately.

A credentialed vulnerability scan logs in to every host and runs thousands of commands with sudo:
during a scan its account usually makes most of the audit records. List it in
`check_auditd_exclude_accounts` (in `playbooks/group_vars/all.yml`, so it applies to every host) and
it no longer counts toward the volume warning. It still counts for retention and disk space, which
are physical: if the scan rotates a week of records away in an hour, that is still reported, with
the scanner named as the cause. The job output shows how much of the scanner's volume comes from
syscall rules and how much from sudo/PAM records, which tells you what an audit rule exclusion would
remove.

To stop auditd recording that account at all (a host change, not part of the health check):
- It is a deliberate exception to the STIG audit requirements: get it approved and recorded first.
- The rules `-a never,exit -F arch=b64 -S all -F auid=<UID>` and the same with `arch=b32` (the form
  of audit's own sample rules), placed before the STIG rules, remove the syscall records: a file
  like `/etc/audit/rules.d/05-exclude-scanner.rules` (`augenrules` merges the files in name order).
  The sudo/PAM records (USER_CMD, USER_START, CRED_*) come from user space and need
  `-a never,user -F auid=<UID>`. Leaving that one out keeps the sudo records, which still show
  what the account ran.
- Use the numeric UID. A name is looked up when the rules load at boot, before IdM/AD (sssd) can
  answer, and a rule that fails to load can stop the rest of the rules from loading.
- STIG hosts make the rules immutable (`-e 2`): a new rule takes effect only at the next reboot.
- The auditd check then reports rules like this only for accounts that are NOT on
  `check_auditd_exclude_accounts`.

**All settings** of this check, with their defaults: [check_auditd](VARIABLES_REFERENCE.md#check_auditd).

### accounts

| Finding | Means | Usually |
|---|---|---|
| `account(s) other than root have UID 0` | full root power under another name | **investigate first**; remove or renumber the account |
| `account(s) with an EMPTY password` | log in without a password | `passwd -l <user>` |
| `3 account(s) not used for 35+ days` | inactive and not locked (STIG) | lock them (`usermod -L`), or list break-glass accounts in `check_accounts_ignore_inactive` |
| `sudo without a password (NOPASSWD) for: alice` | a sudoers entry skips the password | remove it, or allow it on purpose in `check_accounts_nopasswd_allowed` (e.g. `svc_aap`) |
| `the password of svc_aap expires in 6 days` | an account in `check_accounts_expiry_watch` expires soon | **change it before it breaks automation** (and update the Machine credential) |

**All settings** of this check, with their defaults: [check_accounts](VARIABLES_REFERENCE.md#check_accounts).

### certs

| Finding | Means | Usually |
|---|---|---|
| `certificate CN=... in /etc/stigman/stigman.crt expires in 9 days` | a certificate file expires within `check_certs_crit_days` (critical) / `warn_days` (warning) | renew it. For STIG Manager: update the *TLS certificate* credential and run *STIG Manager - deploy*; it restarts only nginx |
| `... in STIG Manager (https://127.0.0.1:443) expires in ...` | the certificate a TLS endpoint serves | the service's certificate, even if the file on disk was already replaced (restart the service) |
| `... in /opt/.../agent_keystore (alias mid) expires in ...` | a Java keystore entry | renew in the keystore (MID Server: ServiceNow's procedure) |
| `could not check the certificate in X` | unreadable file, endpoint not answering, or a PKCS12 keystore without its password | fix the path, or add the Keystore password credential |
| a certificate file is not in the report at all | its folder is not searched (a home folder, an application's own folder), or it is a bundle of more than 10 certificates (listed under *Found but not checked*) | add the folder to `check_certs_discover_extra_dirs` (two levels deep: `[/home, /root]` finds `/home/you/x.crt`), or the file to `check_certs_files` |

What it looks at: `check_certs_files` (globs), the usual directories (`check_certs_discover_dirs`, plus
your own in `check_certs_discover_extra_dirs`; skipping CA bundles), `check_certs_endpoints`,
`check_certs_keystores`. Text (PEM) and binary (DER) certificate files both, the names in any case
(`.crt`, `.CRT`, `.pem`, `.cer`, `.der`). For a PKCS12 keystore, name the variable that holds the
password (`password_env: KEYSTORE_PASSWORD`), never the password.

**All settings** of this check, with their defaults: [check_certs](VARIABLES_REFERENCE.md#check_certs).

### trust

Which trust stores on the host still hold a certificate authority that was compromised or that the
browsers dropped - the list ships with the check (October 2026: the eight eMudhra intermediates and
their roots; yours in `check_trust_extra`) - and the software that carries its own trust logic.
Every certificate is matched by its fingerprint and by its public key. [TRUST_STORES.md](TRUST_STORES.md).

| Finding | Means | Usually |
|---|---|---|
| `the system trust (tls-ca-bundle.pem and 1 more, ca-certificates ...) trusts emSign ECC Root CA - G3 - ...` | the system bundles still hold a dropped root: every OpenSSL / Go / Python / curl client on the host accepts the compromised chains | update `ca-certificates`; or blocklist it (a copy in `/etc/pki/ca-trust/source/blocklist/`, `update-ca-trust`) |
| `... trusts EM DV TLS CA - G3B - its private key is computable from the certificate ...` (**critical**) | a compromised intermediate itself is in a store or an application's bundle | take it out; find out who put it there |
| `2 Python certifi bundles (...) trusts ...` | requests / pip carry their own roots, per environment | `pip install -U 'certifi>=2026.10.19'` in each environment the finding lists |
| `/usr/lib/jvm/.../cacerts 17.0.9 (Java cacerts) trusts ...` | a JDK's own trust store | update the JDK, or `keytool -delete`; a `cacerts` linked to `/etc/pki/java/cacerts` follows the system trust |
| `/usr/bin/node (built-in roots) 22.23.1 ... trusts ...`, `Node.js 22.23.1 is below 22.23.4` | Node carries its own roots | update Node, or start it with `--use-openssl-ca` |
| `container web (root) ... trusts ...` | the image's own bundle | pull or rebuild the image, restart the container |
| `3 Go programs built with a Go before the fix: ...` | a Go program verifies certificates itself; 1.27.3 / 1.26.10 reject the compromised keys | rebuild each with a fixed Go, or get the vendor's build |
| `NSS 3.126.0 is below 3.131.1` | the roots NSS carries (Firefox, NSS clients without p11-kit) | update `nss` |
| `no system CA bundle was read on this host` | none of `check_trust_bundles` exists here | name the host's bundle in `check_trust_bundles` |

A certificate that is in the blocklist is *blocked*: no finding. *AAA Certificate Services* (Sectigo's
root that cross-signed the compromised intermediates) is a **notice** by default - in the report as *Low*, no
finding - because nearly everything chains to it; `check_trust_severity: {"AAA Certificate Services":
warning}` once you decide to blocklist it. The **Trust store report** (below) shows every store read
on every host, and vCenter and ESXi.

**All settings** of this check, with their defaults: [check_trust](VARIABLES_REFERENCE.md#check_trust).

### patching

| Finding | Means | Usually |
|---|---|---|
| `12 security advisories pending, 2 of them rated Critical` | updates that fix security issues are waiting | patch (the *Patch with checks* workflow) |
| `a reboot is needed to finish earlier updates` | new kernel or core libraries are not in use yet | reboot in a window |
| `no package has been updated for 60 days` | older than `check_patching_max_age_days` | patch |
| `cannot check for updates` | dnf cannot reach its repositories (Satellite, mirror) | repository configuration, network, subscription |

**Patch age by group** (1.61.0): when the patching check runs, the report adds the days since each host's last update,
by host group. It changes no finding and does not fail the job.

| Status | Means |
|---|---|
| Late | no update for more than `check_patching_max_age_days` (35) days |
| Due soon (Low) | late within `patch_age_due_days` (7) days |
| On time | the rest |
| No data | the check could not read the last update |

- **The email**: three boxes (*Patching late*, *Patching due soon*, *Oldest update*), the table *Patch age by group*
  (hosts, on time, due soon, late, the oldest, "% on time" over 12 weeks) and the 10 oldest hosts. The workbook
  (`report_email_xlsx: true`) has a sheet with every host, and *Patch age by group* with a Trend line of its "% on
  time", one point a run (an Excel sparkline, 1.62.0).
- **The website** (atlas and brief looks): the same, plus one square per host, the darker the older. Hover a square for
  its host and days.
- **Groups**: `patch_age_groups` lists inventory groups in order (`[SITEA-linux-web, SITEA-linux-db]`); a host goes in
  the first one it is in, else *Other*. Empty (the default): each host's first inventory group.
- **% on time, 12 weeks**: from this template's earlier runs (their `patch_age` job artifact), read from AAP with the
  credential of the strip of past runs (`report_history`). The first run shows this run only. On the website (atlas,
  brief) a Trend column beside it draws every run of the 12 weeks as a line, from the second run on.

<a id="mariadb"></a>

**All settings** of this check, with their defaults: [check_patching](VARIABLES_REFERENCE.md#check_patching).

### mariadb and mysql (health only): the database check

Checks **MariaDB and MySQL** (5.7, 8.0, 8.4; MariaDB 10.x and 11.x; Percona). Pick it in the Health
check as `mariadb`, `mysql` or `database` (the same check), or run it alone with the **Database
health - MariaDB / MySQL** template (`playbooks/database_health.yml`: only this check, on every
database server it is pointed at; it fails a host that has findings, so a workflow can open a
ticket). In the Health check it runs on hosts in `mariadb_hosts`, `mysql_hosts`, `database_hosts`,
`mariadb` or `mysql`, and on any host that has a container name set. It runs status queries only:
no data is read and nothing is changed. It handles a database installed on the host and one in
**podman containers** (one, several, found automatically, or rootless): the client inside each
container is used. **How to set it up, step by step, and how to verify it: [MARIADB.md](MARIADB.md).**

| Finding | Means | Usually |
|---|---|---|
| `MariaDB is not running` | the service or container is down | its log; disk full; a crash |
| `MariaDB is running but the status query failed` | cannot log in, or it hangs | the login (see below); `max_connections` reached |
| `MariaDB refused the login of U (the MariaDB monitor credential) in container X: Access denied ...` (or `in 2 containers (X, Y)`) | the credential's password is not the one U has there: each container has its own root password | the finding's *How to look*: the container's root password, the login by hand, one monitor account for every container (see below) |
| `MariaDB restarted 12 minutes ago` | a restart nobody may have planned | the error log: crash, OOM kill |
| `143 of 151 connections in use (95%)` | clients are about to be refused | the `look:` query shows which user and client hold them; a connection leak in an app |
| `N client connection(s) were REFUSED` | `max_connections` was reached since the last start | as above; raise `max_connections` only if the load is real |
| `40 queries are executing at this moment` | a pile-up: locking or one slow query | `look:` lists the oldest |
| `2 query/queries running longer than 300s` | long-running queries (user / db / seconds / state; never the query text) | the owner decides; `KILL <id>` only after that |
| `replication (default) is broken: IO thread No` | a replica stopped copying | `Last_IO_Error` / `Last_SQL_Error` in the finding |
| `replica ... is 1900 seconds behind` | replication lag | load on the replica; long transactions on the primary |
| `Galera node is not healthy` / `cluster has 2 node(s), expected 3` | Galera cluster trouble | the node's error log; network between nodes |
| `MySQL Group Replication is not healthy` / `has 2 ONLINE member(s), expected 3` | a Group Replication member is not ONLINE, or the group is short (`check_mariadb_group_size`) | `SELECT ... FROM performance_schema.replication_group_members` (in the finding); the member's error log |
| `could not read the replication status` / `... Group Replication members` | the monitoring account lacks a privilege | the grant named in the finding ([MARIADB.md](MARIADB.md#4-the-login-the-mariadb-monitor-credential)) |
| `only 91% of reads come from memory` | `innodb_buffer_pool_size` may be too small | the DBA |
| `3 [ERROR] line(s) in the MariaDB log` | errors in its log in the last day (latest shown) | read them |
| `the MariaDB data directory is on a filesystem 93% full` | MariaDB stops writing when it fills | disk space |

**Performance** (all warnings; `check_mariadb_performance: false` turns them off). Counters that
count since the server started are judged as an average since then, and only after it has run
`check_mariadb_perf_min_uptime_hours` (2): cold caches right after a start are normal. Old
transactions, lock waits, purge lag and open files are judged as they are now. The job's status
line prints the numbers either way: `performance since start, 6 days: 100 queries/s, 3 slow/h, 4%
temporary tables on disk, ...`.

| Finding | Means | Usually |
|---|---|---|
| `mariadb:slow-queries`: `504 slow queries per hour ...` | queries slower than `long_query_time`, on average since the start | the slow query log (the finding says whether it is on) or `performance_schema` (the `look:` query lists the costliest statements) shows which; an index or a rewrite |
| `mariadb:tmp-disk`: `60% of the temporary tables ... went to disk` | sorts and GROUP BYs spill to disk | `tmp_table_size` and `max_heap_table_size` (the smaller one counts); TEXT/BLOB columns always spill |
| `mariadb:full-joins`: `1,440 joins per hour ... read a whole table` | joins with no usable index | the DBA adds the index; they get slower as the tables grow |
| `mariadb:table-locks` | MyISAM / Aria tables locked as a whole are busy | convert them to InnoDB (the `look:` query lists them) |
| `mariadb:row-locks`: `queries waited on average 2,000 ms for a row ...` | transactions wait for each other's row locks | long transactions, or many writers on the same rows |
| `mariadb:deadlocks` | InnoDB rolled back one transaction of each deadlock | the application's order of updates; `SHOW ENGINE INNODB STATUS` shows the latest |
| `mariadb:lock-waits`: `waiting for a lock for 30 s or longer right now ...` | sessions blocked NOW (metadata, table or row locks; who / db / seconds / state, never the query) | the session holding the lock: usually an open transaction or an `ALTER TABLE`. The owner decides before any `KILL` |
| `mariadb:long-transactions`: `2 transaction(s) open longer than 600 s ...` | transactions left open hold their locks and stop purge; `idle (Sleep)` = the application never committed | the application owner; a connection pool that does not commit |
| `mariadb:purge-lag`: `2,500,000 old row versions wait to be purged` | InnoDB history list length: reads slow down, undo grows | the long transaction above |
| `mariadb:open-files` | close to `open_files_limit` | raise `open_files_limit` (and the unit's `LimitNOFILE`) |
| `mariadb:table-cache` | the table cache is full and tables are reopened all the time | `table_open_cache` |
| `mariadb:bufferpool-wait`, `mariadb:log-waits` | InnoDB waited for a free buffer pool page / a full log buffer | `innodb_buffer_pool_size` / `innodb_log_buffer_size` |
| `mariadb:aborted-connects` | many failed connection attempts per hour | wrong passwords, a health probe that does not log in, or a scan |

The performance query reads `information_schema.INNODB_TRX` (needs `PROCESS`, which the
monitoring account already has) and `INNODB_METRICS`; without the privilege those findings are
simply not made, the rest still are.

**Logging in** (full steps: [MARIADB.md](MARIADB.md#4-the-login-the-mariadb-monitor-credential)):

1. **No credential:** the check logs in as `root` over the local socket. That works for host-installed MariaDB on RHEL with sudo; MySQL `root` usually has a password.
2. **Container databases:** official images set a `root` password, so a run without a credential reports `Access denied ... attach the "MariaDB monitor" credential`.
3. **One password does not fit all containers:** each container has its own `root` password (`podman inspect <container> | grep -i ROOT_PASSWORD`). A `root` credential fails on the other containers with one critical finding naming every container that refused it.
4. **Fix:** ask the DBA to create one monitoring account (`'aap_monitor'@'localhost'`) with **no data access** and the same password in every container (SQL below), or set `check_mariadb_containers` to the containers the credential may read.
5. Attach the **MariaDB monitor** credential to the Health check template:

```sql
CREATE USER 'aap_monitor'@'localhost' IDENTIFIED BY '<password>';
GRANT PROCESS, REPLICATION CLIENT ON *.* TO 'aap_monitor'@'localhost';   -- MySQL; MariaDB before 10.5.9
GRANT PROCESS, REPLICA MONITOR ON *.* TO 'aap_monitor'@'localhost';      -- MariaDB 10.5.9 and newer instead
GRANT SELECT ON performance_schema.* TO 'aap_monitor'@'localhost';       -- MySQL Group Replication only
```

`PROCESS` shows other sessions (for long queries). Replication status needs `REPLICATION CLIENT`
(MySQL) or, on MariaDB 10.5.9 and newer, `REPLICA MONITOR`: **`REPLICATION CLIENT` alone is not
enough there.** The password reaches the client only through its environment, never its command line.

<a id="containers"></a>

**All settings** of this check, with their defaults: [check_mariadb](VARIABLES_REFERENCE.md#check_mariadb).

### containers: podman containers, root's and every user's

Finds the podman containers on the host by itself - you list nothing - and checks each one.
Hosts without podman are skipped (`skipped: podman is not installed`, no finding). It is
read-only: it runs `podman ps`, one `podman container inspect` and `systemctl show`, and nothing
that starts, stops or creates anything.

#### NetApp Console (an app profile of this check, 1.84.0)

On a host that runs the **NetApp Console** agent (Private Mode: podman containers named `ds_*`, with or without the `_1` suffix - `ds_traefik_1`, `ds_mongo`) the check adds the Console's own
checks, in the same report - no new job. A host without `ds_*` containers is left alone. Everything is read-only.

| What | How it is read | Finding |
|---|---|---|
| Each `ds_*` container | `podman container inspect`: state, health, restarts, uptime, the version from the image tag | the usual `containers:` findings, named "NetApp Console: ..." |
| The host clock | `chronyc tracking`: offset and synchronized | `console:clock` - *chronyc makestep*, then log in again (a login fails while the clock is off) |
| fapolicyd | active? denials since boot under the agent's folders | `fapolicyd:down` (the check's own) and `console:fapolicyd-denied` |
| auditd | `auditctl -s`: backlog_limit, lost, immutable | `auditd:lost` and others (the check's own), with the job *Linux - auditd tuning* named |
| Disk | the agent's data folder, **found from the containers' volume mounts** (nothing is hardcoded), and podman's storage | `console:disk:MOUNT` at `check_containers_console_disk_warn` (85%) |
| SELinux | `getenforce` | `console:selinux` when it is not enforcing |
| HTTPS | `curl` and `openssl s_client` against the Console's address, asked from the host itself | `console:https-down`, `console:cert` (days left of the answer's certificate and of `cert.pem` in the volume, the earlier one: 30 warning, 7 critical) |
| The certificate volume | `podman volume inspect ds_certs` and `ls` of its mountpoint: `cert.pem` and `privkey.pem` there? The end date of `cert.pem` too | `console:certs-empty` (critical: the Console's login answers 502 through the API gateway; traefik logs *Cert files removed* at each restart) with the commands: a self-signed `openssl req` with the host's FQDN and short name, or the site's own certificate, then `podman restart` of traefik and krakend |
| traefik's variables | `podman exec ds_traefik_1 printenv VM_SNAME VM_FQDN` (read only) | `console:vm-names` (warning): with `VM_SNAME` empty traefik's entrypoint makes no certificate. Set them in the Console's install configuration and recreate the container (NetApp's guide; nothing is changed here) |
| Logs | `podman logs --since` of `ds_occmauth`, `ds_mongo`, `ds_mysql` and `ds_krakend` (the API gateway): lines with error, recover, corrupt or jwt, counted by kind | `console:errors:NAME` from 5 lines (counts by kind only) |

The report gets three sections: **NetApp Console containers**, **NetApp Console host checks** and **Errors in the last 6 hours**; the
findings are in *Start here* and *Findings* as always. The clock, fapolicyd and auditd checks run on a Console host **even in the daily
set** (`check_containers_console_run_checks`): the incidents on such a host were an audit flood and a stopped fapolicyd. A finding of
the clock, disk, fapolicyd or auditd checks is not repeated by the profile; it gets the Console's wording instead.

**A finding's hint and its fix.** ACT runs a finding's *hint* as its evidence, so every hint of the profile only reads (`chronyc tracking`,
`podman volume inspect`, `du`, `df`, a count of log lines) and every value in it is quoted. What to do - `chronyc makestep`, the `openssl req`
line, `podman restart` - is the finding's *fix*: shown with the finding (the card's *What to do*, the table's Finding cell, the job output),
never run.

**Hints and fixes of the profile.** A finding's hint is what ACT runs as evidence, so the profile's own findings carry almost none: empty, `chronyc tracking` for the clock, or one `podman ps` of the container's name and status. Where to look (`curl`, the certificate folder, the variables of traefik, `du`) is in the fix, for a person. The Console's address (`check_containers_console_url`) must be a plain `https://HOST/` address: one with a user, a password or a query string is refused with a warning (`console:url`) and not probed. A mount has one finding, `console:disk:MOUNT`, with the worse of the two checks' severities.

**The generic checks on a Console host.** Their hints are replaced too, since ACT runs them: a container's is a state query (`podman ps` and `podman container inspect --format` with the state, pid and restarts), fapolicyd's `systemctl is-active` and `is-enabled`, auditd's `auditctl -s`, the clock's `chronyc tracking`. The inspect output is cut down on the host to the fields the profile needs, so the containers' environment never reaches the report or ACT. A port that times out or has no route is *unknown*, not critical.

**After ACT's fix.** ACT runs the checks that had findings again. Once all of them have run, the profile's wording and findings are made over the result. A generic finding counts as cleared when its *id* is gone (a count that changed, 5 errors then 6, is the same finding). A finding of the profile (`console:...`) is never called cleared by ACT: it comes from many separate probes, and one that failed looks like "no finding". The report says *not shown again, run the Health check again to see if it is gone*. If the Console's containers cannot be read again, it says so too (`console:inspect`, a warning) and keeps what only that read could give, marked *not checked again*.

**Logs are counted, not shown.** The error, recover, corrupt and jwt lines of a container are counted by kind in one pass (nothing of a
line is kept: it can hold a token or a name); the report says *jwt or token validation x8, signing key x8*, never the text of a line.
Two more checks: a container that shows *Up* whose process is gone (no process id, or no `/proc/PID`) and a service port that refuses a
TCP connect from the host (`check_containers_console_ports`: `ds_occmauth` 8420, `ds_tenancy` 8088) are critical, with the restart as the fix.

Settings: `check_containers_profiles` (`[netapp_console]`, `[]` = off), `check_containers_console_pattern`, `_url`, `_log_containers`,
`_cert_volume`, `_ports`, `_log_hours`, `_errors_min`, `_clock_warn`, `_clock_crit`, `_disk_warn`, `_disk_crit`, `_cert_warn`, `_cert_crit`, `_backlog_min`,
`_run_checks`. All settings: [check_containers](VARIABLES_REFERENCE.md#check_containers).

**Which containers.** Root's (rootful podman) and each user's (rootless podman: only that user
can see them). A user is looked at when a podman process runs as them, when they have *linger* on
(a file in `/var/lib/systemd/linger/`), or when they are in `/etc/subuid` and have container
storage in their home (`~/.local/share/containers/storage`). A user's containers are read **as
that user** (`runuser -u USER -- env XDG_RUNTIME_DIR=/run/user/UID podman ...`), and only when
`/run/user/UID` exists: otherwise podman would create it, and a check must not change anything.
Such a user is listed as `not checked` instead (and reported, below).

**User namespaces off (a STIG setting).** With `user.max_user_namespaces = 0` no user can run podman
at all (`podman ps` as a user fails with `cannot clone ... user namespaces are not enabled in
/proc/sys/user/max_user_namespaces`). The check reads that setting first: at 0 it does not try any
user, reads only root's containers, and says so in one line, `INFO: rootless podman is off on this
host (user.max_user_namespaces = 0): only root's containers read` - no finding. Only a user you named
in `podman_discover_users` gets one warning, naming the setting. A user's `podman ps` that fails with
`user namespaces are not enabled` is taken the same way (no `could not be read` warning).

**Which should be running.** A container should be running when a systemd unit runs it and
starts it at boot (a Quadlet `.container` file with an `[Install]` section, or an enabled unit
from `podman generate systemd` or written by hand), or when its restart policy is `always` or
`unless-stopped`. A container that has neither and stopped with exit code 0 was stopped on
purpose: no finding. A Quadlet or `--new` unit removes its container while the unit is stopped,
so the check also reads the Quadlet files and unit files: a container that should run but does
not exist at all is found too (state `missing`).

**Pods and compose projects too.** Some units start several containers whose names the unit does
not say: a Quadlet `.kube` file or a `podman-kube@` unit (`podman kube play` of Kubernetes YAML), a
unit that runs `podman pod start`, `podman-compose` / `podman compose` / `docker-compose`, or
`podman run` without `--name`. Each such unit is a row of its own (the name of the unit, kind
`pod`, `compose project` ...), and it is down when its unit is not active. A `Type=oneshot` unit
that finished successfully since boot (`podman-compose up -d`) counts as up: its containers run on
without it. Root's units are read from `podman_discover_unit_dirs` (`/etc/systemd/system`,
`/usr/local/lib/systemd/system`), a user's from `~/.config/systemd/user`. Podman's own tools
(`podman-auto-update`, `podman-restart`, the API service) are left out. The containers of a
running pod are listed as containers when they carry the unit's label (Quadlet sets it).

The output has a table of what was found:

```text
OWNER        NAME                       STATE              UNIT                           SHOULD RUN
root         systemd-db                 running            db.service (active)            yes
root         web                        running            -                              yes
alice        web                        missing            web.service (failed)           yes
bob          web                        exited (3)         -                              no
not checked: carol - no /run/user/1003 (the user is not logged in and linger is off): ...
```

Every finding names the owner, and its `look:` command runs as that owner (paste it as root):

| Finding | Means | Usually |
|---|---|---|
| `container X (owner O) should be running (...) but it does not exist / it exited with code N` (critical) | a container that should run is down, or its systemd unit failed | read the `look:` output (the unit's status, the container's log, the journal). Start it the right way: `systemctl start UNIT` for a unit (as a user: `runuser -u O -- env XDG_RUNTIME_DIR=/run/user/UID systemctl --user start UNIT`), `podman start X` for a plain container. Service watch does this for you, with approval |
| `required container X ... does not exist` / `is not running` (critical) | a container in `check_containers_required` is missing or stopped | create or start it; fix its name in the setting |
| `container X (owner O) is running but its healthcheck reports unhealthy` (critical) | its own healthcheck fails | `podman inspect X` shows the last healthcheck output (`State.Health.Log`); the container's log |
| `container X (owner O) stopped with an error: it exited with code N, 2.5 hours ago` (warning) | a container that is not meant to run all the time stopped with an error in the last `check_containers_recent_hours` (24) hours | its log. Older crashes are not reported |
| `container X (owner O) has restarted N times - a restart loop` (warning) | more restarts than `check_containers_restart_warn` (3), counted by podman or by its systemd unit | its log shows why it keeps stopping |
| `container X (owner O) was killed by the out-of-memory killer` (warning) | the kernel killed it for memory | more memory on the host, or a higher memory limit on the container |
| `user U (uid N) has containers that should run (...) but linger is off` (warning) | the user's containers stop when they log out and do not start at boot | `loginctl enable-linger U` (as root) |
| `user U (uid N) has podman containers ... and N unit(s) that should start at boot, but they could not be checked: no /run/user/N` (warning) | the user has units that should start at boot (a Quadlet with `[Install]`, an enabled unit) but is not logged in and has no linger: none of their containers run now. A user with only container storage (an admin who once ran podman) is listed under `not checked:` and gets no finding | if they should run: `loginctl enable-linger U`. If not, leave them out: `podman_discover_ignore: ['U/.*']` |
| `the containers of O could not be read: podman ps failed ...` (warning) | podman (or systemctl) failed for that owner: a blind spot | run the `look:` command to see the error (storage problems, `podman system migrate` needed after an upgrade ...) |
| `podman_discover_users names U, but rootless podman is off on this host (user.max_user_namespaces = 0, a STIG setting ...)` (warning) | you asked for U's containers, but no user can run podman on this host | run U's containers as root, or take U out of `podman_discover_users`. The other users get no finding: `INFO: rootless podman is off on this host` |

**Settings** (roles `podman_discover` and `check_containers`; [VARIABLES_REFERENCE.md](VARIABLES_REFERENCE.md)):

| Setting | Default | What it does |
|---|---|---|
| `podman_discover_enabled` | `true` | `false` = do not look for containers (the check says `skipped`) |
| `podman_discover_rootless` | `true` | also look at users' containers |
| `podman_discover_users` | `[]` | more users to look at, e.g. `[appsvc]` when the rules above miss one |
| `podman_discover_unit_dirs` | `[/etc/systemd/system, /usr/local/lib/systemd/system]` | where root's own units that run podman are looked for (a user's: `~/.config/systemd/user`) |
| `podman_discover_ignore` | `[]` | containers to leave out: regular expressions that must match the **whole** name or `OWNER/NAME`, e.g. `['test-.*', 'alice/.*', 'root/scratch']` |
| `check_containers_required` | `[]` | containers that must exist and run: a name (any owner) or `OWNER/NAME`, e.g. `[stigman-api, alice/web]` |
| `check_containers_recent_hours` | `24` | how recent a crash must be to be reported |
| `check_containers_restart_warn` | `3` | restarts above this = a restart loop |

**To verify it** on one host: run the Health check with `health_checks: containers` and a Limit of
that host; compare the table with `sudo podman ps -a` and, for a user,
`sudo runuser -u alice -- env XDG_RUNTIME_DIR=/run/user/$(id -u alice) podman ps -a`. Service watch
uses the same way of finding containers ([SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md)).

**All settings** of this check, with their defaults: [check_containers](VARIABLES_REFERENCE.md#check_containers), [podman_discover](VARIABLES_REFERENCE.md#podman_discover).

### containers, database, service watch: which one does what

Three jobs look at podman containers. They find the containers the same way
(`roles/podman_discover`), but each answers a different question:

| | **containers** (Health check) | **mariadb** (Health check, or *Database health* alone) | **Service watch** |
|---|---|---|---|
| Asks | is every container alive and stable? | is the database *inside* working, and fast? | something is down: why, and what fixes it |
| Looks at | every container, pod and compose project (`podman ps -a`, Quadlet files, systemd units): down, unhealthy, crashed, restart loops, OOM kills, linger | connections, long queries, replication, Galera / Group Replication, its log, its disk, and performance (slow queries, lock waits, open transactions ...) | the containers that should run: down or unhealthy |
| Then | a finding (a ticket) | a finding (a ticket) | ACT's root cause and a recommended fix, which waits for approval (`watch_mode: approval`, the default) |
| Run it | daily, every host | daily with the Health check; hourly alone for the database team | from its AAP workflow, when you want a diagnosis and a fix to approve (on demand, or on a schedule for the hosts that matter) |

**One outage, one finding.** When a database container is down and both checks run in the same
Health check, the outage is reported once: as `containers:down` (or `:unhealthy`), whose summary
then says *it is a MariaDB/MySQL database container, so the database is down too (mariadb:down is
not reported separately)*. The containers check has the better finding for that: how the container
is run and how to start it. The database check still reports `mariadb:down` when the containers
check does not (it is not running in the same job, or it does not report that container - one
that has no unit and no restart policy, so nothing says it should run), and the *Database health*
template always reports it.

The same goes for the **services** check: root's systemd unit that runs a container (or a pod)
that is down is reported by the containers check, and the services check's `unit-failed:UNIT` (or
`unit-down` / `unit-flapping`) for that unit is left out and named in that finding (*the services
check sees its systemd unit web.service fail too (unit-failed:web.service is not reported
separately)*). A failed unit that runs no container stays the services check's.

Service watch and the Health check can both see the same container down: the watch acts on it
(within minutes), the Health check records it (once a day). On hosts where Service watch runs, a
daily `containers:down` for a watched container usually means the watch could not bring it back.

## Troubleshoot (`playbooks/troubleshoot.yml`)

For "something is wrong on this host": pick the area and the job runs the commands an experienced
admin runs first. Each is printed under a line saying what it shows, and the matching health
checks run too. Read-only. Findings do not fail this job: you asked for a look, not a verdict.

| Area | Commands (what they show) | Checks |
|---|---|---|
| overview | uptime, failed units, disk, memory, recent errors, recent reboots | disk, mounts, services, performance, time, logging |
| disk | space and inodes, biggest directories on the fullest filesystem, deleted-but-open files, files over 1 GiB, journal size | disk, mounts |
| performance | load, top, vmstat, memory users, disk latency (iostat), load history (sar), OOM kills | performance |
| service (`ts_service`) | its status, why it stopped (result, exit code, restarts), its log, dependencies, unit file, listening ports | services (plus that unit) |
| network (`ts_target` host:port) | addresses, routes, DNS servers, name lookup, TCP connect, route taken, firewall, connection counts | network (plus that target) |
| selinux | mode, today's denials, audit2why, changed booleans, local file labels | selinux |
| fapolicyd | status, today's denials, rules, enforcing? | fapolicyd |
| login | sshd log, faillock lockouts, failed logins, SSSD domain status, authselect, clock offset | accounts |
| time | chrony tracking and sources, timedatectl, configured servers | time |
| logs | errors, top error senders, rsyslog and its queue, journal size | logging |
| mariadb (or mysql) | (the MariaDB / MySQL health check) | mariadb |

Add `use_act=true` and ACT reads everything collected and explains the root cause
([ADDING_ACT.md](ADDING_ACT.md)).

**All settings** of this job, with their defaults: [troubleshoot](VARIABLES_REFERENCE.md#troubleshoot).

## fapolicyd denials (`playbooks/fapolicyd_denials.yml`)

What fapolicyd blocked, and what to do about it: each host's denials from the audit log, ACT's analysis of them,
and one report of every host - emailed (`report_email_to`) and on the report website, as every report job. ACT
only reads: the job collects the evidence (the denials, the rules, and for each denied file its package, hash,
trust entry and SELinux label) and ACT explains it. It runs nothing on the host. It is ACT's own playbook
(`vendor/act/ansible/playbooks/fapolicyd_denials.yml`, which posts a Teams card when the Teams webhook credential
is attached), then the report.

**The template:** Playbook `playbooks/fapolicyd_denials.yml`; your Linux inventory; credentials **Machine** and
**ACT model key** ([ADDING_ACT.md](ADDING_ACT.md#1-the-act-model-key-credential)), and the Teams webhook one if you
want the card too. Variables: `target` (the group; or a Limit of hosts - no `localhost` needed) and, optional,
`fapolicyd_since: yesterday` (an `ausearch -ts` keyword: `recent` = 10 minutes, `today` the default, `yesterday`,
`this-week`, `boot`). A daily schedule just after midnight with `yesterday` reads the whole day before. A template that runs
`vendor/act/ansible/playbooks/fapolicyd_denials.yml` itself posts to Teams only and sends no email: change its
Playbook to this one.

**How the report reads (1.67.0).**

- **At a glance first:** the tiles (denials, hosts with denials, programs denied, fapolicyd not running, hosts read), then
  the top 5 programs and the top 5 hosts.
- **One table of the denials**, a row for each program and file, over all the hosts: how many, on which hosts, last seen,
  and ACT's verdict (*Fix proposed*, *Analysed*, *ACT error*). The **Host** and **Program** lists above it keep the rows
  that have the one you choose. Every column sorts, and **Columns** and **CSV** work as on every table.
- **The hosts** under it: fapolicyd, auditd, denials, programs.
- **ACT's analysis as cards (1.82.0):** *What to do first*, then one card for each denied file over all the hosts. A card
  has ACT's confidence, its evidence (what ACT read, then the denial lines), and numbered steps, a **Copy** on each command.
  The approval is said once above the cards: every fix changes what fapolicyd trusts, so it needs your ISSO / change approval.
- **When ACT's answer names no file**, that host's answer stays a closed section under the cards, as before; the rail lists
  the sections only, never the hosts.
- **The email is short:** the tiles, the most frequent denials, the hosts with a problem, *What to do first* and a table of the causes. The workbook
  (`report_email_xlsx: true`) has every denial and every host.

| The report shows | Means | Do |
|---|---|---|
| a card with steps such as `fapolicyd-cli --file add ...` (or, on a host whose answer names no file, ACT's closed section) | fapolicyd blocked a program; ACT says whether it looks legitimate and the narrowest trust entry or rule | review it with your ISSO - a trust entry or a rule is a security-control change - then apply it by hand |
| `fapolicyd not running` (red) | application allow-listing is off | the [fapolicyd](#fapolicyd-playbooksfapolicydyml) job: why, and the fix to approve |
| `auditd` not active | denials are not recorded: the job sees none | `systemctl start auditd` |
| *No denials* while things are blocked | the deny rules do not audit (`deny` or `deny_syslog` instead of `deny_audit`) | `deny_audit` in the rules (the RHEL default rules use it) |
| *No denials* | each host's window: `nothing denied from <start> to <run time> (since today)` | - |
| *Denials not read* | fapolicyd and auditd run, but the audit log's denials did not come back (ausearch failed or did not run) - never counted as "no denials" | the host's job output |
| *Denials ACT's read did not see* (1.158.0) | ACT's own `ausearch` read an empty stdin, not the audit log (SA-FAPO-01, with pipelining): its analysis did not cover them. The counts are the job's own read (`--input-logs`) | run **fapolicyd** for the changes |
| *Not read* | the host could not be reached | as for any job: the inventory, the credential |

ACT runs only on a host with denials or a problem; the others cost no model call. A host whose ACT status is in
`fapolicyd_fail_on` (`[error]`: ACT could not answer) fails after the report; `[]` never fails one. The health
check's `fapolicyd` check (above) counts the denials without ACT.

ACT uses the provider and model of every ACT job (`site_act_provider`, `site_act_models`, `site_act_model` -
[ADDING_ACT.md](ADDING_ACT.md)). Before 0.45.5 this job passed neither: ACT used its own default model
(`gemini-3.1-pro-preview`), or the one in root's `~/.config/act/config.json` on a host where someone set up ACT by
hand, and a model your team has no access to fails with *HTTP 403: Your team does not have access to this model*.
A template whose Playbook is `vendor/act/ansible/playbooks/fapolicyd_denials.yml` still has that problem: change it
to `playbooks/fapolicyd_denials.yml`.

## fapolicyd (`playbooks/fapolicyd.yml`)

fapolicyd in one pass on each host, one report, one list of changes to approve - and, every morning, [workflow
36](WORKFLOWS_AND_SCHEDULES.md#36-fapolicyd-with-an-approval-daily): the check, an approval step in AAP, the changes
made. It reads (a Check run too), proposes one line per change, and makes only the lines approved.

**What it looks at, in this order:**

1. **What keeps fapolicyd down.**
   - Trust files it cannot read: `fapolicyd.trust`, `trust.d` and each file in it, against the owner, group and mode
     the fapolicyd package gives its own (`root:fapolicyd`, `0644`, folders `0750`). `fapolicyd-cli --file add` under a
     STIG umask of 077 leaves `root:root 0600`.
   - SELinux labels not the policy's (`restorecon -n`).
   - `db_max_size` too small: fapolicyd's own journal lines, or - while it is down - an estimate from the trust files and
     the RPM files. `auto` where fapolicyd 1.4+ sizes its database itself (RHEL 9), else a number (RHEL 8). The new value
     is checked with `fapolicyd-cli --check-config` before any restart.
   - Not enabled at boot: `enable fapolicyd at boot (it is disabled)`.
   - Not running: `permissive: 0 -> 1` and `restart fapolicyd (it is ...)` - it starts **blocking nothing**, logging what
     it would block.
2. **What it blocked - or, permissive, would block** (since `fapolicyd_since`).
   - A file on the host: `trust file: <file> size <n> sha256 <hash>` - that file as it is now, added to `trust.d/site-approved`,
     set to the package's `root:fapolicyd 0644`. A changed file is a new line.
   - A container's file - a container's SELinux label, a container program (`crun`, `conmon`, `podman` ...), a path in
     container storage, or a process in a podman container's cgroup: `allow rule: ...` into `rules.d/36-site-approved.rules`
     - that program and that file for a file bind-mounted from the host, container storage's folder (`allow perm=any all :
     dir=/var/lib/containers/storage/overlay/`) for a file inside an image, whose path in the audit log names nothing on
     the host. That rule lets anything in container storage run: prefer rootful containers (quadlet units) on a STIG host.
   - **A container runtime run from memory** (`podman exec` / `docker run` failing): the rootful runtime runs a copy of
     itself from memory, so the audit record has `exe=/` (crun) or `exe=/runc` (runc) and no file path (the report says
     `/ (run from memory: /usr/bin/crun)`). Since 1.158.0 that is the **container profile** (below): one line,
     `container profile: 04-site-container-profile.rules - ...`. Any other program run from memory is for a person: the
     job's own rules never name `exe=/`, and `exe=` only names a program that is a file on the host.
   - **A podman host, before anything is blocked:** a host whose podman storage has images - root's
     (`/var/lib/containers/storage`, or `graphroot` in `/etc/containers/storage.conf`), or a user's own
     (`~/.local/share/containers/storage`, or `rootless_storage_path`) - gets that same `allow rule: allow perm=any all :
     dir=<storage>/overlay/` as a line to approve, so the containers keep running when fapolicyd starts enforcing. Not
     offered when a rules file already has it. A user's own storage says so in the line: anything they put there may then
     run. `podman` in `fapolicyd_rules_offer` (on by default; take it out to wait for a block, as before).
   - What a person had to do by hand before 0.52.0 is now a line to approve too:
     - **`trust update: <file> size <n> sha256 <hash>`**: a trusted file that changed since. Its entry in the trust
       file that holds it (the vendor's too) gets the file's size and hash as they are now.
     - **`reload trust database (fapolicyd-cli --update)`**: a file trusted as it is (or an RPM file that still matches
       its package) that fapolicyd has not loaded.
     - **`reinstall package: <name-version> (<file> does not match it)`**: an RPM file `rpm -V` says changed. The package
       is reinstalled at the same version (`dnf reinstall`), checked with `rpm -V` after. A reinstall is not put back
       if fapolicyd fails later: it only restores the package's own files.
     - A file over `fapolicyd_rules_hash_max_mb` (512 MB), up to `fapolicyd_rules_large_mb` (4096): a `trust file:`
       line like any other, marked *a large file* in the report.
     - `fapolicyd_rules_offer` turns each of these off (`[]`: all for a person, as before).
   - Still for a person: a file in a folder users can write (move it to a system folder first, and the next run offers
     its trust entry), a file too large even so, one whose path a trust line cannot hold, rules in fapolicyd's own
     files.
3. **The rules files' clean-up** - `remove rule: <file>: <rule>` (commented out, marked, never deleted) and
   `rename rules file: <a> -> <b>`:
   - no change in what runs: a repeated rule, a wildcard (`dir=/home/*/bin/` - fapolicyd has none, it matches nothing),
     a rule for an RPM-owned file;
   - **blocks more** - a rule that allows everything, or a system folder (`/usr/lib/`) or user folder opened to any
     program; a renamed file that holds deny rules: made **only while fapolicyd is permissive** (or
     `fapolicyd_rules_when_enforcing: true`), and never beside `permissive: 1 -> 0`;
   - lets more through: a file that sorts after `41-shared-obj.rules`, renamed `39-...`.
   - **Never proposed (1.79.15):** a rule that lets Ansible's module files run from its remote tmp folder - the
     connecting user's `~/.ansible/tmp` (`ansible_user`, or the SSH user), root's `/root/.ansible/tmp` under become,
     `remote_tmp` / `ansible_remote_tmp` (`~name/...` too), and any folder named `.ansible*` whoever logs in; a rule
     on a folder above one of them (a user's home, `/root/`; not `/home/`, `/tmp/`, `/var/tmp/`) too, and each value
     of a comma list on its own. Without it no job, this one too, can run on the host. The report lists it under
     *Kept: needed by Ansible*. A rule on all of `/var/tmp/` is still reviewed as before.
   - **Pipelining** (`pipelining = True` in `ansible.cfg`, `[ssh_connection]`) runs Ansible's modules without those
     files, and the rule is no longer needed. Not turned on by this job.
   fapolicyd's own files and `35-site-containers.rules` are reviewed, never changed.
4. **Back to enforcing:** `permissive: 1 -> 0`, on a quiet day.

After the changes, fapolicyd is restarted, or its rules (`fagenrules --load`) or trust (`fapolicyd-cli --update`)
reloaded, and checked in the same go on the host - once it says it took them (*Ruleset identity*, *Updated*), running,
and a program (python) starting twice. **Running before and not after - or a program no longer starts: everything put
back** (owner, mode, label, fapolicyd.conf, the rules and trust files) and fapolicyd restarted. Down before and still
down: the fixes stay, its journal in the report, the host fails after the report. When getting fapolicyd running fails
on a host (put back, still down, refused), the trust and rules changes approved for it wait - they come again once it runs.

**Ansible still runs there (1.79.15).** fapolicyd up is not enough.

1. Before fapolicyd takes the change, a **guard** is armed on the host (a systemd timer). Unless the job disarms it,
   it puts every file back and fapolicyd as it was by itself after `fapolicyd_rules_guard_seconds` (600; getting
   fapolicyd running: `fapolicyd_fix_guard_seconds`). It covers a change that keeps Ansible from even logging in.
2. Right after the change, before any other task - after fapolicyd's own put-back too - a new connection
   (`meta: reset_connection`) runs a module from its file (`command: true`, pipelining off for it).
3. When that fails, everything is put back over `raw` (no module needed): the files, the rules built again, and
   fapolicyd as it was (restarted when it ran; stopped when it did not - the change may have started it). A second
   new connection checks that a module runs there again.
4. The report says *rolled back* and why. When putting it back failed, or no module runs there after it: *failed*,
   the backups stay on the host (the report names the folder), and the guard stays armed.

When Ansible runs there, `compiled.rules` is checked against the rules files (`fagenrules --check`).

**ACT** (`fapolicyd_act: true`, the *ACT model key* credential): ACT explains what fapolicyd blocked, in the report, by
its own headings - evidence only, it runs nothing. The **fapolicyd denials** job (above) remains for that alone.

**The templates:** see [workflow 36](WORKFLOWS_AND_SCHEDULES.md#36-fapolicyd-with-an-approval-daily) - *fapolicyd -
check* and *fapolicyd - approved*, both `playbooks/fapolicyd.yml`, your Linux inventory, the *Machine* credential (sudo).
By hand, without the workflow: one template of the same playbook, **Check** on launch, the approved lines in
`fapolicyd_approved` exactly as the report gives them, a Check run, then for real. A line is made only on a host where
this run proposes it again; a line the job never gives (or one copied with a host name after it) changes nothing anywhere.

**Bringing a host back without an outage:** the workflow does it by itself, one morning at a time - the first approval
gets fapolicyd running permissive (its trust files, `db_max_size`, enabled, started); the next ones let through what it
would block and clean up the rules; on the first quiet day it offers `permissive: 1 -> 0`. A RHEL STIG requires
`permissive = 0`: the report shows a permissive host in red. The audit log must keep a day (`ls -l /var/log/audit/`;
`num_logs`, `max_log_file` in `/etc/audit/auditd.conf`).

| The report shows | Means | Do |
|---|---|---|
| *Low - would be (permissive)* | fapolicyd let it through and logged it (Low: nothing blocked now) | approve its change before enforcing |
| *rolled back* (red) | fapolicyd failed after the change, a program no longer started, or Ansible could no longer run a module there: all put back | its journal, or the reason, in the report |
| *Kept: needed by Ansible* | a rule on Ansible's remote tmp folder: never proposed for removal | nothing - or turn on pipelining, then it is no longer needed |
| *failed* with *the backups stay in ...* | Ansible could not run a module after the change, and putting it back did not finish | wait for the guard (its seconds after the change), or put the files back from that folder by hand |
| *still down* (red) | it was down, the fixes are made, it still does not start | its journal; the next cause |
| *refused* | a line the job never gives, `auto` where fapolicyd cannot, or a change that blocks more while enforcing | correct the line, or approve permissive first |
| *Approved, made on no host* | made already, outside the Limit, a file that changed since, or not the report's exact line | nothing - or copy the line again |
| a rule's number without its text | the rules changed since that block | read the rule from the time of the block |

**All settings**, with their defaults: [fapolicyd](VARIABLES_REFERENCE.md#fapolicyd), and the advanced ones of its two
parts, [fapolicyd_fix](VARIABLES_REFERENCE.md#fapolicyd_fix) and [fapolicyd_rules](VARIABLES_REFERENCE.md#fapolicyd_rules).

### The container profile (1.158.0)

A **rootful** container runtime runs a copy of itself from memory (a protection against CVE-2019-5736). That copy has
no file, so fapolicyd does not trust it, and the stock rule `deny_audit perm=any pattern=ld_so : all`
(`30-patterns.rules`) denies every file it opens. The container never starts: `crun: error while loading shared
libraries: libsystemd.so.0 ... Operation not permitted` (runc: `libresolv.so.2`, *can't copy bootstrap data to pipe*).

| Runtime | Who | In the audit log | Needs |
|---|---|---|---|
| crun | rootful podman (EL9 default) | `exe=/ comm=3 uid=root`, no path | the 8 crun lines (+ podman's storage when it is moved) |
| runc | docker / containerd as root | `exe=/runc comm=6` (or 7 for `exec -ti`), no path | the 2 runc lines |
| runc | rootful podman with `runtime = "runc"` (EL8) | `exe=/runc` | the runc lines, with podman's state folders |
| - | rootless podman, rootless docker | nothing denied | nothing |

**What the job reads on each host** (never from the denials alone - a window, a lost read or a rotated log must not hide it):

- **podman** (in `fapolicyd_rules_ctr_path`): rootful when root's storage has images or containers, or root has a quadlet
  unit (`/etc/containers/systemd`), or podman is installed and nobody uses it yet. Where root uses it, `podman info` gives
  its runtime and its storage (`graphRoot`, `runRoot`); otherwise, or when that fails, `storage.conf` and `containers.conf`. Only users' own storage:
  *rootless only*, nothing to add.
- **docker / containerd**: rootful when `docker.service`, `docker.socket` or `containerd.service` is enabled or running.
- **The runtimes' own denials** over `fapolicyd_rules_ctr_since` (`week-ago`), wider than the job's window, and their
  error in the journal (`fapolicyd_rules_ctr_journal_days`, 7). A runtime seen denied is in the profile even when no tool
  was found.

**The profile** - allow **open** only (never execute), for root, for that copy only:

```
allow perm=open uid=0 exe=/ comm=3 trust=0 : ftype=application/x-sharedlib trust=1
allow perm=open uid=0 exe=/ comm=3 trust=0 : path=/etc/ld.so.cache
allow perm=open uid=0 exe=/ comm=3 trust=0 : path=/etc/passwd
allow perm=open uid=0 exe=/ comm=3 trust=0 : path=/etc/nsswitch.conf
allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=/usr/share/zoneinfo/
allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=/run/crun/
allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=/run/containers/
allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=/var/lib/containers/
allow perm=open uid=0 exe=/ comm=3 trust=0 : dir=/data/containers/         (only when podman's graphroot is /data/containers/storage)
allow perm=open uid=0 exe=/runc trust=0 : ftype=application/x-sharedlib trust=1
allow perm=open uid=0 exe=/runc trust=0 : path=/etc/ld.so.cache
```

Lab-proven on EL9 (fapolicyd 2.0.1, podman 5.8 with crun 1.29, docker 29 with containerd's runc), enforcing, stock rules:
pull, run, `exec -i` / `-ti`, health checks, build, `--init`, quadlet restart, compose, kube play, bind mounts - zero
denials, also after a reboot. podman with runc (EL8) adds `/run/runc/` and podman's state folders to the runc lines (not
lab-run). A moved graphroot: its parent when it ends in `/storage`, else the folder itself - never a system folder.

**One line to approve:** `container profile: 04-site-container-profile.rules - podman crun - 8 rules`. It names what was
found and every folder beyond the fixed ones (a moved storage or runroot, another runtime's state folder): a host whose
setup changes gets a new line. Approved (workflow 36 or `fapolicyd_approved`), the job writes **its own file**
`rules.d/04-site-container-profile.rules` - a header and the profile's rules, nothing else; only this job writes it, and it
only grows (the rules approved before stay first, the new ones after; none is ever taken out). A file of that name without
the job's header line is a site's own: never written over (SA-FAPO-09). The file gets
the package's owner and group (`root:fapolicyd`), `0644`, `restorecon -F`. No other rules file is ever rewritten,
reordered or re-encoded: the 1.157.0 line in `05-site-container-runtime.rules`, hand-made lines, a site's own sets and
`deny` lines all stay where they are (a duplicate allow is harmless; the report says *also in 05-site-container-runtime.rules
(kept as it is)*). Before anything is written, `fagenrules --check` must say `rules.d` is what fapolicyd has loaded
(else refused, SA-FAPO-07); then `fagenrules --check`, `fagenrules --load` (a failed load is put back), fapolicyd and a
program checked as for every rules change, and the file taken out again (or put back) when fapolicyd fails.

**In place** means: each line in a rules file that sorts before `30-patterns.rules` (first match wins), and in
`compiled.rules` (`fapolicyd-cli --list`). A lab or hand-made `05-site-containers.rules` with the lines counts. The same
line in `50-local.rules` does not (SA-FAPO-03). Run again: *in place (8 rules)*, nothing offered.

**The rules review and "RPM-owned":** a rule is proposed for removal as "RPM-owned: trusted already, adds nothing" only
when its subject itself says `trust=1` (and no `exe=/` or memfd). Any other subject may match an untrusted root program
(a runtime run from memory), which the ld_so pattern rule denies whatever the file's trust: never proposed.

**Limits (known, accepted):**

- SA-FAPO-07 compares `rules.d` with `compiled.rules`. A plain `fagenrules` run (without `--load`) rebuilds
  `compiled.rules` without telling fapolicyd: such a pending change is invisible to the check and is loaded with the profile.
- Another job or a person writing `04-site-container-profile.rules` during the same run: the job's write wins. Only this
  job is meant to write that file.
- **fapolicyd denials** with ACT on may update an old ACT copy on the host (`roles/site_act/tasks/old_copies.yml`, every
  ACT job does, ACT on or off).

**The report:** *Container runtimes* - each host that runs containers or had a runtime denied: podman (as root, its
runtime and storage, or *rootless only*), docker / containerd, the users with rootless containers, the runtimes' denials
since `week-ago`, the profile's state (*in place*, *missing N of M rules*, *not needed (rootless only)*).

**Not in the profile, on purpose:**

- `allow_filesystem_mark = 1` or overlay in `watch_fs`: fapolicyd then sees inside every container, and the programs in
  the images (busybox, musl) are denied. No narrow rule exists for "whatever is in an image". Leave both at the defaults.
- The subject `exe=/ comm=3 uid=0 trust=0` cannot tell crun from other fileless root code with fd 3. That is why the
  profile allows only opening trusted libraries and a few runtime folders, never execute.
- Rootless containers: nothing was denied in the lab (native overlay, pasta/slirp4netns). fuse-overlayfs, FIPS mode or
  a site's own deny rules for `/home` can change that: the job then shows the denials as any other.

Settings: `fapolicyd_rules_ctr_profile` (`false`: no profile), `fapolicyd_rules_ctr_path`, `fapolicyd_rules_ctr_since`,
`fapolicyd_rules_ctr_journal_days`, `fapolicyd_rules_ctr_containers_conf`, `fapolicyd_rules_ctr_quadlet_dirs`. The health
check counts the runtimes' denials too (`check_fapolicyd_ctr_since`, `week-ago`: *container runtime denial(s)*).

### fapolicyd troubleshooting codes (SA-FAPO-*)

| Code | You see | Cause | Fix |
|---|---|---|---|
| SA-FAPO-01 | *nothing denied* (or *Denials ACT's read did not see*) while programs are denied | `ausearch` without `--input-logs` reads its stdin when that is a pipe - Ansible with pipelining - finds nothing and says `<no matches>` | 1.158.0: every job's own read uses `--input-logs`; ACT's own read in **fapolicyd denials** still has it (the report counts the job's read and lists the difference) |
| SA-FAPO-02 | `crun: error while loading shared libraries ... Operation not permitted`, `podman exec` / `docker run` fail; *container runtime denial(s)* | the rootful runtime's copy run from memory, denied by the ld_so pattern rule | approve the `container profile:` line |
| SA-FAPO-03 | *a profile rule in a file fapolicyd reaches too late* | the line is in a file that sorts after `30-patterns.rules` | take it out there; the profile file sorts first |
| SA-FAPO-04 | *podman's runtime is ...: the profile knows crun and runc only* | another OCI runtime (krun, youki ...) | decide by hand: `fapolicyd --debug-deny --permissive` lists what it opens |
| SA-FAPO-05 | *rolled back* after the profile | fapolicyd did not take the rules (its journal in the report) | the journal lines; `fapolicyd-cli --check-config`; run again |
| SA-FAPO-06 | the profile offered again while the file has the lines | the file is there but not loaded (`compiled.rules` lacks them) | review `fagenrules --check`, then `fagenrules --load` by hand (the job refuses to load while rules.d differs from what is loaded: SA-FAPO-07) |
| SA-FAPO-09 | *04-site-container-profile.rules exists and is not this job's* | a site's own file of that name (no site-automation header line) | rename it, or merge its rules by hand; then run again |
| SA-FAPO-07 | *refused: the rules files differ from the rules fapolicyd has loaded* | a change left in `rules.d` without loading it; the approved change would load it too | review it (`fagenrules --check`, `compiled.rules`), load or undo it, run again |

## auditd tuning (`playbooks/auditd_tuning.yml`)

**Linux - auditd tuning** (1.79.13). A container host can freeze while podman restarts its containers. The STIG's
`delete` and `perm_mod` rules fill the kernel's audit backlog, and the kernel prints the records to the console:
`kauditd_printk_skb: N callbacks suppressed`. This job reads the audit settings that decide how big a burst can be,
says what is too small, and - only as approved - makes it bigger. **It never reboots**, and never changes `-e`, `-f`
or any STIG rule.

What it reads on each host (read only, also in Check):

- the kernel now: `auditctl -s` (enabled, backlog_limit, backlog, lost, backlog_wait_time);
- the boot: the running kernel's `audit_backlog_limit=` (`/proc/cmdline`) and each kernel's (`grubby --info=ALL`);
- `/etc/audit/auditd.conf`: `q_depth`, `overflow_action`, `flush`, `freq`;
- `/etc/audit/rules.d/`: `-b` and `--backlog_wait_time` in `10-base-config.rules`, and `-e 2` (immutable);
- podman, and the containers' storage.

The report says what is too small, what is set but waits for the next reboot (*set; takes effect at the next reboot -
immutable*), the records lost since boot, and the **changes to approve**, one line each:

| Change | What it does | When it takes effect |
|---|---|---|
| `backlog` | `-b 8192` and `--backlog_wait_time 60000` in `10-base-config.rules` (its `-D` and `-f` lines kept) | now (`augenrules --load`); with immutable rules (`-e 2`) at the next reboot |
| `queue` | `q_depth = 8192` and `overflow_action = SYSLOG` in `auditd.conf`, then `service auditd restart` | now |
| `kernel` | `grubby --update-kernel=<kernel> --args=audit_backlog_limit=8192`, only on the kernels without it or lower (the boot entries backed up first) | at the next reboot |
| `containers` | **off by default** (`auditd_container_exclude: true`; **ISSO approval needed**): `-a never,exit -F dir=/var/lib/containers/storage/overlay` (and the rootless storage of `auditd_container_users`) in `05-containers.rules` | now, or at the next reboot (immutable) |

A value already bigger is kept, never lowered (`-b 32768` stays). In `05-containers.rules` only the missing exclusion
lines are added; other rules there stay. Each file is backed up first (`<file>.site-bak-<time>`; the boot entries in
`/var/lib/site-automation/auditd-tuning/<time>`), and a backup that fails stops the change. A rules load that fails
fails the job, with what `augenrules` said. `systemctl` refuses to restart auditd, so the job uses
`service auditd restart`, and only for `auditd.conf`. A restart that fails puts `auditd.conf` back and restarts again;
the job then fails and says so. The sizes are settings: `auditd_backlog_limit`, `auditd_backlog_wait_time`,
`auditd_q_depth`.

1. Launch **Linux - auditd tuning** (Machine credential with sudo), a Limit of container hosts. It reads only.
2. Read the report (or the job output): each host's lines under *Changes to approve*.
3. Approve them, either way:
   - **the workflow** ([WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#52-auditd-tuning-with-an-approval));
   - **by hand**: launch it again with `auditd_tuning_approved` - each line as the report gives it, or its first word
     (`backlog`, `queue`, `kernel`, `containers`), or `<host>: <line>` for one host. Run it in Check first.
4. With immutable rules, the rules and the kernel argument apply at the **next reboot you plan anyway**. Until then the
   next run says *set; takes effect at the next reboot - immutable*.

The health check's auditd part warns when records were lost or the backlog is below `check_auditd_backlog_min` (8192),
and points here.

## Certificate report (`playbooks/cert_report.yml`)

The certs check on every host, and **one table**, soonest expiry first: days left, date, host,
subject, and where the certificate is. Hand it to whoever renews certificates. It fails the hosts
with a certificate inside `check_certs_warn_days`, so a workflow can open tickets
(`site_fail_on: []` keeps it green: a report only).

**Emailed** with `report_email_to` (Linux and Windows: `win_cert_report.yml`). In the email the table
is coloured: **red** = expired, **amber** = expires within `check_certs_warn_days` (30), **Low** =
within `check_certs_notice_days` (60), the rest plain with a green "ok". Windows:
`win_check_certs_warn_days` / `win_check_certs_notice_days`.

**The expiry timeline** (1.64.0): the report adds what expires next, above its tables. It changes no finding and does
not fail the job. `cert_timeline: false` leaves it out.

| Where | What you get |
|---|---|
| The website (atlas and brief looks) | the next `cert_timeline_days` (120) on one axis, a row per system, a mark at each expiry date, today on the left |
| The email, and the other looks | three boxes and the table *Certificates to renew, soonest first* |
| The workbook (`report_email_xlsx: true`) | a *Timeline* sheet: every certificate that expires within `cert_timeline_days` |
| The job output | one line with the numbers and the three soonest, then a line per system |

How to read the timeline:

- **A mark** is one certificate at its expiry date. An expired certificate sits at today.
- **A number in a mark**: that many certificates close together, on one day or on days so near that their marks
  would sit on each other. The mark is at the first one's date and wears the worst one's colour. Its tip has each
  certificate with its own date.
- **The bands** behind the marks are the report's own days. Each band has its word and its days above the axis.

  | Band | Linux | Windows |
  |---|---|---|
  | Critical | `check_certs_crit_days` (14) or less, or expired | `win_check_certs_crit_days` (7) |
  | Warning | up to `check_certs_warn_days` (30) | `win_check_certs_warn_days` (30) |
  | Low | up to `check_certs_notice_days` (60) | `win_check_certs_notice_days` (60) |
  | OK | later | later |

- **Status is never colour alone.** Each mark carries its level's icon (or its number), each row its worst level as a
  word under its name (*Worst: Critical*), each band its word.
- **Hover a mark**, or Tab to it: the certificate, the host, the issuer, the expiry date and who renews it. A mark of
  many names the first six.
- **Names beside the marks**: only where they fit without touching. Every name is in the list below the timeline.
- **A row per system**: `cert_timeline_groups` lists inventory groups in order (`[SITEA-linux-web, SITEA-linux-db]`); a
  host goes in the first one it is in, else *Other*. Empty (the default): each host's first inventory group. Over 8
  rows, the ones that expire last share *Other*.

*Certificates to renew, soonest first* lists what is Critical, Warning or Low: level, certificate, system, host, expiry
date, days left and **Renewed by** (the template *Certificate renewal - CSRs*; Windows: *Windows certificate renewal -
CSRs*). With `cert_timeline_days` below the report's notice days the list still has all of them, and says how many
expire after the timeline's days. Left out, as they are not renewed on the host: trust store certificates. A
certificate whose date could not be read stays in the report's own table.

**Found by itself** (the report only; `cert_report_discover: false` turns it off):

- **TLS ports:** every listening TCP port is asked once for its certificate, on the address it listens
  on, with a 3-second limit (`check_certs_probe_timeout`), at most 25 ports
  (`check_certs_discover_ports_max`). Ports that are plain text are never touched
  (`check_certs_discover_ports_skip`: 22, 25, 53, 80, 389, 3306, 5432 ...), nor the ones you listed in
  `check_certs_endpoints`. Shown as `TLS port 8443, java (https://127.0.0.1:8443)`.
- **Java keystores:** `*.jks`, `*.keystore`, `*.p12`, `*.pfx` in `check_certs_discover_keystore_dirs`
  (`/etc`, `/opt`, `/srv`, Tomcat's folders), and the ones running Java programs use
  (`-Djavax.net.ssl.keyStore=...`). A JKS is read without its password; a PKCS12 that needs one is
  listed under **Found but not checked** - no password is ever guessed. To check it, add it to
  `check_certs_keystores` with `password_env` and a *Keystore password* credential. The JDK's own
  trust stores (`cacerts`) are skipped.

- **The trust store:** every file in `check_certs_trust_dirs` (`/etc/pki/ca-trust/source/anchors`,
  where `update-ca-trust` takes the CA certificates the host trusts, such as the DoD roots), whatever its
  name, text or binary. Shown as `/etc/pki/ca-trust/source/anchors/DoD_Root_CA_3.crt (trust store)`,
  with its date and colour, but **never a finding, a ticket or a CSR**. A certificate there is not this
  host's own: its CA renews it. When it does, put the CA's new certificate in that folder and run
  `update-ca-trust`. The system bundle `update-ca-trust` builds from it (`/etc/pki/tls/certs/ca-bundle.crt`)
  is never read: it holds hundreds of public roots.
- **Bundles:** a found file with more than 10 certificates (`check_certs_discover_max_per_file`) is listed
  under **Found but not checked**, with how many. To check each certificate in it, add it to
  `check_certs_files`.

**Windows** (`win_cert_report.yml`): every machine store is read, not only Personal, Web Hosting and
Remote Desktop: Trusted Root, Intermediate Certification Authorities, Other People, ... (where
*Automatically select the certificate store* puts a `.cer` file). A certificate there with its private key
is checked like the others; one without is listed as `... (trust store)` when it expires within
`win_check_certs_notice_days`, never a finding or a ticket (`win_check_certs_trust`, details in
[WINDOWS.md](WINDOWS.md#windows-certificate-report)). Remote Desktop's certificates are left out of the
report and the renewal (Windows renews them): `win_check_certs_remote_desktop: true` puts them in.

The weekly health check (`certs` in `health_checks`) does not search by itself, so it opens no
tickets for certificates nobody listed; set `check_certs_discover_ports` / `_keystores: true` on it
when you want that.

**Placeholders:** postfix makes its own certificate when it is installed,
`/etc/pki/tls/certs/postfix.pem` (subject `O=SomeOrganization, OU=SomeOrganizationalUnit, C=--`),
self-signed for one year and never renewed. On every host with postfix it expires a year after the
install. A found one is listed under **Found but not checked** (one row for all the hosts) and is never
a finding, a ticket or a CSR, in the report and in the health check (`check_certs_placeholder_subject`).
A real certificate put in its place (a host that relays mail) has a real subject, so it is checked and
renewed. A ticket already open for a placeholder gets the usual "passes again" note on the next run
(resolved with `servicenow_resolve_cleared`).

**Left out:** hosts whose certificates something else renews, such as Satellite and its Capsules
(`satellite-installer`, never by hand). They are listed under **Found but not checked** and get no ticket.
Name them in either setting, or both; each takes a list or one string with commas:

| Setting | Leaves out | Example |
|---|---|---|
| `cert_skip_hosts` | hosts by name, as in the AAP inventory: any case, `*` and `?` wildcards, a short name matches the full one | `[sat01, '*capsule*']` or `sat01, *capsule*` |
| `cert_skip_groups` | every host in these AAP inventory groups (default `[sat]`) | `[sat, appliances]` |

Set them in the template's Variables, or in `all.yml` so the report and the renewal both get them.
The health check still checks these hosts (with `[sat]`: the Satellite web UI's certificate,
`playbooks/group_vars/sat.yml`).

**Reported, but renewed by hand** - IdM, AAP, any server whose certificates are put in place by its own
tool: name it in `cert_renew_skip_hosts` (or its group in `cert_renew_skip_groups`), not in
`cert_skip_hosts`. It stays in the report, and the Certificate watch still opens its tickets, each one
saying *Renewed by hand: this host is named in cert_renew_skip_hosts (idm01) - the certificate renewal
job makes no CSR for it*. The renewal lists its certificates with that reason and makes no key, no CSR.
The same forms: a list or one string with commas, any case, `*` and `?`, short names.

## Trust store report (`playbooks/trust_report.yml`)

The trust check on every Linux host, and **one table** of every trust store and program read - the
system bundles, p11-kit, Java cacerts, Python certifi, Node, podman containers, an application's own
files, Go programs - with what each holds, worst first: the proof of what was looked at, and the
checklist of what to update. Read-only - with
`check_trust_remove: true` it takes the listed certificates out (the system trust blocklisted, Java
entries deleted, certifi and application bundles cut, every file backed up first; Check mode shows
the plan) and reads the hosts again. Fails the hosts that (still) hold a compromised or dropped CA, so
a workflow can open tickets. Emailed (`report_email_to`). Weekly, and on demand when a CA incident is
announced (add its certificates to `check_trust_extra`). [TRUST_STORES.md](TRUST_STORES.md).

## Windows trust store report (`playbooks/win_trust_report.yml`)

The Windows servers' certificate stores (Trusted Root, Intermediate CAs, the roots Windows Update
keeps, Trusted Publishers, the connecting account's), every Java `cacerts` and Python `certifi` bundle,
against the same list as the Linux report; the same tables, worst first, emailed. A certificate in the
Disallowed store is blocked. `check_trust_remove: true` puts the certificate in the Disallowed store
(Windows' blocklist, it wins over every other store) and deletes it from the store it was in, deletes
Java entries, cuts certifi bundles, backups first; Check mode shows what would go. The Windows health
check's `weekly` set runs the check `trust` too. [TRUST_STORES.md](TRUST_STORES.md#windows).

## VMware trust store report (`playbooks/vmware_trust_report.yml`)

vCenter's trusted root store and each ESXi host's trusted CA certificates, against the same list, from
the controller with a *VMware vCenter* credential (no inventory; `vmware_vcenters` for several). One
table, worst first, emailed as the other VMware reports; the job fails when vCenter or a host holds a
listed certificate. `vmware_trust_esxi: false` reads vCenter only. `check_trust_remove: true` deletes
the chain from vCenter's trusted roots and replaces each host's trusted CA list without it (Check mode
shows what would go; the account needs *Certificate Management > Manage*).
[TRUST_STORES.md](TRUST_STORES.md).

## Certificate renewal: the CSRs (`playbooks/cert_renew_csr.yml`)

For every certificate the certificate report flags (it expires in 30 days or less,
`check_certs_warn_days`, or has expired), the job makes a new private key and a certificate signing
request (CSR) on the host: a certificate in a file (text or binary), one served on a port, one in a
keystore. It attaches the CSR to the certificate's ServiceNow incident. The renewal sends no email:
the CSR goes on the ticket (ServiceNow's own notifications tell its assignment group). Making a CSR
changes nothing in use: the old certificate works until it expires.

**How renewals connect to tickets, catalog requests and installs:**

1. The report, the incident/request and the CSR all share one window (`check_certs_warn_days`, default `30` days). Changing it on the workflow updates all three.
2. **Incident mode (default):** the PKI team submits the CSR and attaches the issued certificate to the incident; a person installs it.
3. **Catalog mode:** set `cert_renew_servicenow: catalog` to order each CSR from your PKI's ServiceNow catalog item instead of incidents (Linux, Windows, VMware and network devices; see [CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md)).
4. **Approved install (catalog mode):** run the *Certificate install* workflow for Linux and Windows ([CERT_INSTALL.md](CERT_INSTALL.md)) or vCenter and ESXi ([VMWARE.md](VMWARE.md), "Certificates of vCenter and the ESXi hosts").
5. **vCenter and ESXi:** use `VMware - certificate report` and `VMware - certificate renewal` for vCenter and ESXi CSRs.

| Setting | Default | What it does |
|---|---|---|
| `check_certs_warn_days` | `30` | Days before expiry to flag, open a ticket/request and make a CSR |
| `cert_renew_servicenow` | `incident` | `catalog` orders the PKI catalog item instead of opening incidents |
| `cert_install_ca_bundle` | `""` | Local DoD PKI CA bundle to complete chains when PKI sends only `.cer` |

**Per certificate:**

1. It reads the certificate: the subject and the names (subjectAltName: DNS, IP, email, URI) - from its
   file (a binary, DER, file too), from the port that serves it, or from its keystore entry (the entry
   with a key; a keystore password from `check_certs_keystores`).
2. It makes a new key on the host and a CSR with exactly the same subject and names, signed with
   `cert_renew_digest` (sha256).
   - RSA keys are at least `cert_renew_key_bits` (2048); a bigger old key keeps its size.
   - An EC certificate gets a new key on the same curve.
   - It uses the `openssl` command, so it works on RHEL 8 (OpenSSL 1.1.1) and RHEL 9 (3.x), in FIPS mode.
3. It checks the CSR before keeping it: the CSR verifies, its key is the new key, and its subject and
   names are exactly the old certificate's. If not, it keeps nothing and says "make this CSR by hand".
4. It keeps the files in `cert_renew_dir` (`/etc/pki/tls/renew`, made 0700):
   - `<name>-<8 characters>.key` (0600);
   - the `.csr`;
   - a `.json` with where it came from, the old serial and expiry, and the AAP job.

   The key never leaves the host and never appears in the job output.
5. It finds the certificate's open incident, or opens one. The incident is the one *Certificate watch*
   opened, found by the same correlation ID (workflow 7). It attaches the CSR (`<common name>-<8 characters>.csr`)
   and adds a work note: the certificate, where it is, who issued it, the names, where the new key is,
   and the next steps. Every CSR gets a ticket, whatever `servicenow_min_severity` says: critical
   (14 days or less, `check_certs_crit_days`, or expired) or warning (15 to 30 days).

**Run again:**
- The pending key and CSR are reused, so the CSR the PKI already has stays valid.
- A CSR already on its ticket is not attached again. A daily run adds nothing until the certificate changes.
- Once the new certificate is installed, the old one is no longer flagged.
- The folder keeps its files until you remove them.

**One certificate in several places** (its file, a chain file, served on a port) gets one CSR, and the
work note lists every place. The watch opens a ticket for each place; the CSR goes on one of them, and
each of the others gets a work note saying which ticket has the CSR.

**Where the issued certificate goes** - step 3 of the next steps on the ticket:

| The certificate is | Step 3 says |
|---|---|
| in a file | install it with the new key in place of the file |
| in a binary (DER) file | the same, converted first: `openssl x509 -in <issued> -outform DER -out <file>` |
| in a Java keystore or a PKCS12 file | the commands that put the new key and the issued certificate in the keystore, under the same alias, after a copy of the keystore (`cp -p <keystore> <keystore>.bak`, `openssl pkcs12 -export`, `keytool -importkeystore`) |
| served on a port, its file not found | find where that service keeps its certificate and key, and replace both |

**A certificate served on a port** is matched to its file when the file is in `check_certs_files` or in
one of the folders the report searches (`check_certs_discover_dirs`, two levels deep: `/etc/pki/tls/certs`,
`/etc/pki/nginx`, `/etc/nginx`, `/etc/httpd/conf.d`, `/etc/stigman`, and `/etc/stigman/nginx/tls`
where *STIG Manager - deploy* puts nginx's certificate, plus `check_certs_discover_extra_dirs`). Its
file not found, it gets its CSR from the port, and the ticket says to find the file. Add the file to
`check_certs_files` and the next CSR names it. Certificates of services that renew their own (AAP's
internal CA, for one) are left out by their issuer: `cert_renew_exclude_issuer`. To see what the job would do with a certificate that is not
expiring yet, run it with **Check**, a **Limit** of that host and `check_certs_warn_days: 400`: it says
"would make the CSR" or why not, and changes nothing.

**Step 3 of the next steps** says to install the issued certificate in place of the file. When
something else deploys that file, a copy by hand is overwritten, so `cert_renew_install_notes` writes
another step 3 for paths that start with a given folder. The default covers STIG Manager
(`/etc/stigman/`): put the issued certificate and the new key in the AAP credential *TLS certificate*,
then run *STIG Manager - deploy*. Add your own: `{'/opt/app/certs/': 'App: ...'}`.

**Never renewed here** (each listed in the job output with the reason):

| What | Why |
|---|---|
| a host in `cert_skip_hosts` or `cert_skip_groups` (`[sat]`) | Satellite renews its own certificates with `satellite-installer`; left out of the certificate report too |
| a host in `cert_renew_skip_hosts` or `cert_renew_skip_groups` | renewed by hand (IdM, AAP ...): still in the certificate report, and its tickets say no CSR comes from here |
| a file found only in `check_certs_discover_extra_dirs` (`/home`, `/root` ...), unless `cert_renew_extra_dirs: true` | those folders are searched so the report shows what is there (a test certificate, a copy someone left); a CSR for each would only add work. A file there that is also under `check_certs_discover_dirs`, or listed in `check_certs_files`, is renewed |
| a path matching `cert_renew_exclude` | something else renews it: Satellite and Capsule (katello, foreman, candlepin, pulp, puppet), and subscription-manager on every registered host (`/etc/rhsm`, `/etc/pki/consumer`, `entitlement`, `product`). Check the report's *Where* column and add your own paths |
| issued by a CA matching `cert_renew_exclude_issuer` (`O=Katello`, `Puppet CA`) | Satellite's or Puppet's own CA |
| a CA certificate in a chain file | a CA has no CSR from you: put the CA's new certificate in the chain file |
| a self-signed certificate (unless `cert_renew_self_signed: true`) | it does not come from a PKI. With the setting on, it gets a CSR, so the PKI issues a real certificate in its place (a STIG wants PKI certificates); `cert_renew_issuer` does not apply to it |
| a CA's own certificate (a root: key usage *Certificate Sign*) | a CA has no CSR from you, even with `cert_renew_self_signed` |
| a self-signed certificate only for `localhost` | a PKI issues no certificate for it, even with `cert_renew_self_signed` |
| a package's placeholder: postfix's `postfix.pem` (subject `O=SomeOrganization`, `check_certs_placeholder_subject`) | not a real certificate: a PKI issues nothing for that subject, even with `cert_renew_self_signed`. A found one is not even checked |
| in the trust store (`check_certs_trust_dirs`, `/etc/pki/ca-trust/`) | a certificate the host trusts, not its own: its CA renews it. Put the CA's new certificate in the anchors folder and run `update-ca-trust`. Your server's own certificate belongs in `/etc/pki/tls/certs` (its key in `/etc/pki/tls/private`) |
| a keystore's trusted entry (`trustedCertEntry`), or a certificate in a PKCS12 without its key | one the program trusts, not its own |
| not matching `cert_renew_only` / `cert_renew_issuer` | your filters, e.g. DoD PKI only: `cert_renew_issuer: 'O=U\.S\. Government'` |

A certificate whose CSR cannot be made fails the job with the reason, for example a subject openssl
cannot write back, or a kind of name it cannot copy. The other certificates are still done.

**Earlier than 30 days:** the CSR comes when the certificate report flags the certificate. For a longer
PKI round trip, set `check_certs_warn_days: 60`, as a survey on the workflow, so the report, the
tickets and the CSRs use the same number.

**Attachment refused:** some instances only allow some file extensions or types (`File extension not
allowed: csr`, `Invalid file type: text/plain`). A refused CSR is attached again as `<name>.txt`
(`cert_renew_attach_retry_txt`, on), and the work note names that file. Refused again, the CSR goes in
the work note instead, and the job fails and says so: copy it from the note, and ask for `.csr` (or
`.txt`) attachments to be allowed on the instance (`glide.attachment.extensions`). To name every CSR
`.txt` from the start: `cert_renew_attach_ext: txt`. A run again finds the CSR under either name and
attaches nothing more. The ServiceNow account needs to add attachments to incidents (the `itil` role
does).

**Try it first:**
- Run with **Check** (`--check`): it lists what it would make and attach, and writes nothing on the
  hosts or in ServiceNow.
- Without the ServiceNow API credential, the job prints each CSR so you can copy it by hand.

**All settings** of this job, with their defaults: [check_certs](VARIABLES_REFERENCE.md#check_certs)
(`cert_skip_hosts`, `cert_skip_groups`, `cert_renew_*`).

## POA&M status (`playbooks/poam_status.yml`)

Reads `poam/poam.csv` (see [poam/README.md](../poam/README.md) for the columns and how to export
from eMASS):

| Finding | Means |
|---|---|
| `POA&M 1001 [CAT II]: ... - OVERDUE by 12 days` | open item past its scheduled completion date (critical) |
| `POA&M 1002 ...: due in 20 days` | due within `poam_due_soon_days` (30) |
| `... scheduled completion date "TBD" is missing or not a date` | fix the date in the list |
| `open CAT I finding V-123456 (...) on 2 asset(s) in collection Production has no POA&M item` | STIG Manager cross-check: an open CAT I/II finding that no POA&M item covers |

It also lists "maybe ready to close": items whose STIG findings are no longer open in STIG
Manager.

**The STIG Manager cross-check** is optional. It needs a Keycloak client that may use the
client-credentials grant, with the scope `stig-manager:collection:read`, and a grant in the
collections it reads. **Your realm owner creates that client**; nothing here changes the realm.
Then create the *STIG Manager API* credential (token URL
`https://<keycloak>/realms/<realm>/protocol/openid-connect/token`, client ID, secret), and set
`poam_stigman_api: https://<stigman>/api`.

**All settings** of this job, with their defaults: [poam](VARIABLES_REFERENCE.md#poam).

## ServiceNow tickets (`playbooks/servicenow_tickets.yml`)

A workflow step after a check. For each finding at or above `servicenow_min_severity`:

- **no open ticket** for that problem on that host → it opens an incident: short description
  `[site-health] host: summary`; description with the host, check, finding, the `look:` command,
  and ACT's analysis if ACT ran; urgency/impact from the severity; assignment group, category
  and configuration item from the settings.
- **an open ticket exists** → it adds a work note `Still failing at ...`
  (`servicenow_note_repeats`).
- **a host that was targeted but never reported** → a ticket too (not reached, login failed). The
  check job stays green for a host it could not reach (`site_unreachable_fails`); this ticket is
  where it shows.
- **a problem that cleared** (its check ran again and passed) → a work note on its ticket, or it
  resolves it with `servicenow_resolve_cleared: true`. A finding still there, but below
  `servicenow_min_severity`, has not cleared: its ticket stays open (a certificate renewal ticket at
  warning, for one).

Tickets are matched by a correlation ID (`site-health:<host>:<check>:<finding>`, hashed), never
by text, so the same problem always updates the same ticket. Without the ServiceNow API credential
it only prints what it would open. If no check results reach it at all (the check step died before
checking any host), it fails, so a broken schedule shows red instead of green.

**All settings** of this job, with their defaults: [servicenow](VARIABLES_REFERENCE.md#servicenow).

## ServiceNow - test ticket (`playbooks/servicenow_test_ticket.yml`)

Proves the ServiceNow setup end to end, with the same calls and settings as the tickets step. Six
steps, each PASS, WARN or FAIL with what usually causes a failure:

| Step | What it does | FAIL usually means |
|---|---|---|
| 1 connection | logs in and reads one incident | certificate (CA), DNS, firewall or proxy; HTTP 401 = user or password; 403 = no `itil` role; 404 = a path after the host name in the Instance URL |
| 2 settings | `servicenow_assignment_group` and `servicenow_caller` exist | the name differs from ServiceNow's |
| 3 open | opens a low-priority incident: `[site-automation test] ... safe to close` | the account may not create incidents (`itil`), or ServiceNow refused a value (it says which) |
| 4 read back | reads it back: number, state, group, caller; prints a link | the account may not read it; WARN if the group did not stick |
| 5 work note | adds a work note | the account may not update incidents |
| 6 resolve | resolves it (`servicenow_test_resolve: false` leaves it open) | WARN only: your instance needs another resolved state or close code (`servicenow_resolved_state`, `servicenow_close_code`) |

As *Check* (a dry run) steps 1 and 2 run, and 3 to 6 are only printed. Set up, run and verify it:
[SERVICENOW_SETUP.md](SERVICENOW_SETUP.md).

## ServiceNow health (`playbooks/servicenow_health.yml`)

From the controller: does the instance answer its REST API, and how fast
(`servicenow_slow_seconds`)? Is every MID Server **Up**, **validated** and reporting, on one
version, its queue moving, without open MID Server Issues? And on the MID Server **hosts** (Windows,
the group `servicenow_mid_hosts` of the Windows inventory): each MID service running, its agent log
written lately, SEVERE lines, JVM restarts, the drive, the instance URL - all in this one job and its
report ([SERVICENOW_SETUP.md](SERVICENOW_SETUP.md#mid-servers)). Hourly is a good schedule. Alert with
an AAP **notification** (email) on failure when the API is down: a broken ServiceNow cannot take tickets.

A **self-hosted** instance: its front-end nodes (group `servicenow_nodes`, over SSH: each `snc_<env>.service`
running and starting at boot, the node's stats page on 127.0.0.1 - JVM memory, semaphores, the scheduler,
transactions -, its localhost log, `/glide` and `/`, memory and swap, fapolicyd's denials), its database host
(`servicenow_db_hosts`: MariaDB, `/database` and the data dir's disk, the database's size against it, its largest
schemas and tables, its growth and when the disk fills - the size kept in a small JSON file there, the job's one
write -, fapolicyd) and the cluster (`sys_cluster_state`) - in the same report, usually from a second template,
*ServiceNow health - nodes* (`servicenow_health_part: nodes`, the Linux inventory)
([SERVICENOW_SETUP.md](SERVICENOW_SETUP.md#self-hosted-instance)).

**All settings** of this job, with their defaults: [servicenow](VARIABLES_REFERENCE.md#servicenow).

## Patch hosts (`playbooks/patch_hosts.yml`)

Installs updates with dnf - on RHEL 7 and its clones with yum (0.89.0: `yum check-update`, then
`yum -y update`; any ansible-core) - (`patch_security_only` for security fixes only, `--security` on
yum; `patch_exclude` for packages never updated here). `patch_packages` and `patch_exclude` may be text from a
survey or `-e` (`kernel*`, `kernel*, glibc`): each name is kept whole (1.70.5). Then:

0. **The updates each host has, first** (1.1.0): before any snapshot, each host is asked which updates it has -
   `dnf check-update` (`yum check-update` on RHEL 7), read-only, in Check mode too, with the same
   `patch_security_only`, `patch_exclude` and `patch_packages` as the update. A host with none is listed as
   `UP TO DATE - nothing to patch` and left out - **no snapshot, not patched** - the job not failed for it; the
   last lines list them: `2 host(s) up to date, nothing to patch: ...`. A check that does not answer (a
   repository not reached) leaves the host in, as before, and the update itself says what is wrong.
   `patch_update_check: false`: no check - every host gets its snapshot and its update run.
   **Up to date, but a reboot pending** (1.70.5): the last run installed updates with `automatic_restarts: false`.
   With `automatic_restarts: true` such a host goes on, is rebooted and its services checked
   (`UP TO DATE, but a REBOOT IS PENDING`). Without it, the host is listed `up to date, REBOOT PENDING`.
1. **One host at a time** by default. For batches, set `patch_serial` in the template's Variables
   or the survey (`patch_serial: 10`; in `all.yml` it does nothing).
   **A host that fails or is lost goes in the report, and the others go on** (1.74.0,
   `patch_continue_on_failure: true`). That is a dnf error, no return after its reboot, or a host lost mid-run.
   It is marked **COULD NOT PATCH** with its reason and the step it got to, and nothing touches it again in
   that run. Its snapshot is kept. The job fails at its end ("The report", below).
   `patch_continue_on_failure: false`: the rollout **stops** at such a host, as before 1.74.0. The rest of its
   batch stops at its next checkpoint: before its snapshot, or right before its install. No later batch starts.
   Those hosts are **NOT STARTED** in the report. A host left out on purpose (a never-patch group, a protected VM, up to date) never stops it.
2. **A host that cannot be reached when the job starts** (switched off, a firewall, ssh or its login
   refused) is listed as `NOT REACHED - <why>` and left out - not patched, no snapshot - and the
   other hosts are patched. The report lists it under *Could not patch* (1.74.0). Its last lines list them all:
   `2 host(s) not reached, not patched: web07... (...); web09... (...)` - fix the network, then run
   it again for those (Limit). No host reached at all: the report says so, and the job's message points at
   the machine credential. A host lost **later** (it went down halfway, or did not come back from its reboot)
   is listed as `LOST mid-run` or `DID NOT COME BACK after reboot` (step 1).
   `patch_skip_unreachable: false`: a host not reached goes on to be patched, and is lost there.
   **A host with neither dnf nor yum** (not a RHEL-like Linux) is listed as `NO DNF OR YUM - <its OS>`
   and left out the same way, and the last lines list them:
   `1 host(s) with neither dnf nor yum, not patched: ...`. `patch_skip_unsupported: false`: such a
   host fails at the update.
3. **A host that is not ready** - it answers, but the job cannot become root on it (sudo refused,
   its password wrong or missing: the template's Machine credential needs *Privilege Escalation
   Method* `sudo` and, when sudo asks for one, the *Privilege Escalation Password*), or it has less
   than `patch_min_free_mb` free in `/var` - is listed as `NOT READY - <why>` (the login banner left
   out; for a refused sudo, sudo's own last line, such as `sudo: a password is required`) and left
   out; nothing is changed or cleaned up on it. The last
   lines list them: `1 host(s) not ready, not patched: ...`. Fix it, then run again for those.
   `patch_skip_not_ready: false`: such a host goes on to be patched, and fails there.
4. **No automatic restarts** unless `automatic_restarts: true` (the survey or the template's
   Variables). Without it, a host that needs a reboot is listed ("reboot it by hand, or run again
   with automatic_restarts: true"). With it, the job reboots only when `needs-restarting -r` says
   so (`patch_reboot: when_needed`), and **never** hosts in `patch_never_reboot_groups`
   (`aap_hosts`). A host without `needs-restarting` (install `dnf-utils`), or where it fails, counts
   as needing a reboot after updates were installed - the job says so.
5. After the update (and reboot), **every service that was running before and starts at boot
   (`systemctl is-enabled`: enabled) must be running again**. If one is not, the host is
   **PATCHED - SERVICES DOWN** in the report (1.74.0): it was patched, and needs a look before any roll back.
   The others go on. A service that was running but does not start at boot is a **WARN** line when it is
   gone after, never a failure (1.70.5). That covers one started by hand (disabled), or by D-Bus, a socket
   or another unit (static, indirect). Look whether it should run.
   `patch_compare_services: all` fails on those too.
6. Never patches hosts in `no_patch` (vendor appliances), `aap`, `aap_hosts`, `sat`, `netapp` or
   `netapp_console_hosts`. `no_patch` and the AAP hosts are **always** protected: a list you write yourself
   (`patch_never_patch_groups`) adds groups, it cannot remove these (1.70.5: `no_patch` too).
   It also refuses the machine running the job (1.70.5), by any name:
   - a `local` connection, or the name `localhost`;
   - an address that is a loopback (`127.0.0.1` over ssh too) or one of its addresses;
   - its full host name (`aapctl.example.mil`; a short name alone is no proof), or a name that resolves to one of
     those addresses;
   - the same `/etc/machine-id`.
7. Never patches a host on the **VMware protected lists** - the VMs the snapshot cleanup never
   touches: one of its groups is in `vmware_protected_groups`, or its name, short name,
   `vmware_vm_name` or VM in vCenter matches `vmware_protected_vms` or
   `vm_snapshot_cleanup_exclude_vms` (`*` and `?` allowed, any case). Set those lists in `all.yml`
   (not only in the snapshot cleanup template's Variables), so this job sees them too. To patch
   them anyway, each one after its own snapshot: "Protected VMs" below.
   **Each host's VM is looked up whenever those lists name VMs** (1.70.5), also without `patch_snapshot`. So a host
   whose inventory name is not its VM name (`app01` is the VM `critical-db`) is still protected. Attach the
   **VMware vCenter** credential to the template: without it the job stops before any host is contacted.
   `patch_protected_vm_lookup: false` compares the inventory names only (the host, its short name, `vmware_vm_name`).

Run it as **Job type: Check** first: it lists what would be updated and changes nothing
([DRY_RUNS.md](DRY_RUNS.md)).

### The report (1.74.0)

The job sends a report like the other jobs: the email (`report_email_to`), the website (`report_web_dest`) and the
workbook. Then it fails when a host could not be patched or needs a look. That happens only after every other host
is done and the report is sent. `patch_fail_on_could_not: false` keeps the job green.

- **At a glance**: *Patched*, *Up to date*, *Could not patch* and *Skipped on purpose*. *Not started* shows only
  when `patch_continue_on_failure: false` stopped the rollout.
- **Start here**: the first three hosts that need a look.
- **Could not patch or needs a look**, worst first: the host, its reason, the step it got to, what to do, and its
  snapshot.
- **Patched**: each host's updates, whether it was rebooted, and the services it stopped (WARN).
- **Up to date** (a pending reboot flagged) and **Skipped on purpose** (no_patch, AAP, protected).
- **Patch by hand** (1.74.1): the hosts of `patch_by_hand_hosts` and `patch_by_hand_groups`, with their updates and
  whether a reboot is pending (below).

| Reason | What it means |
|---|---|
| `LOST mid-run` | the job lost the host at a step. It may be half updated |
| `DID NOT COME BACK after reboot` | the reboot did not finish in `patch_reboot_timeout` |
| `PATCHED - SERVICES DOWN` | patched, but a service that starts at boot is not running |
| `FAILED during update` | dnf or yum failed. The error's last lines are in the report |
| `FAILED before the update` | a step before the update failed. Nothing was installed |
| `NO SNAPSHOT` | the snapshot step failed (`patch_snapshot`) |
| `VM NOT FOUND`, `TWO VMs`, `WHICH VM IS NOT SURE` | its VM in vCenter is not sure: set `vmware_vm_name` |
| `OLD SNAPSHOT IN THE WAY` | its VM still has an old `patching` snapshot (`patch_snapshot_replace`) |
| `REFUSED` | it is the machine running the job |
| `NOT READY`, `NO DNF OR YUM`, `NOT REACHED` | left out before patching (steps 2 and 3) |
| `NOT STARTED` | the rollout stopped first (`patch_continue_on_failure: false`) |

A host's snapshot is never deleted or replaced for it. The report says `snapshot patching kept - roll back from it
if needed`.

**A dry run** (Job type Check) sends the same report, titled `DRY RUN - Patch hosts`. It goes on its own page
and index line ("Patch hosts - dry run"), never over the real run's. Its files go in the folder `dry-run/` of the
website, whatever `report_web_page` and `report_web_latest` say. The approver sees the hosts that could not be
patched before approving. A dry run never fails the job, so the workflow's approval can follow it.

The ServiceNow step of the workflow does not change: the report opens no incident.

**The last lines** (1.1.0) are a table of every host: its updates (`3 pending`, `up to date`, or why it was left
out: `NOT REACHED`, `NOT READY`, `NO DNF OR YUM`) and its snapshot (`took "patching" of VM web01`,
`reused "patching" from 2026-11-09 08:12 UTC of VM web01`, `none - physical (...)`, `not needed - up to date`,
`none (patch_snapshot is false)`; in a dry run: `would take`, `would reuse`).

### Patch by hand, and never a reboot (1.74.1)

Some hosts are patched by a person, never by the job. List them in `all.yml`:

```yaml
patch_by_hand_hosts: [db01, "app0?.example.mil"]   # whole or short names, * and ?, any case
patch_by_hand_groups: [oracle_db]                  # every host in these inventory groups
```

- The job **never patches or reboots** them, and takes **no snapshot** of them.
- It still **checks** them, read-only: `dnf check-update` (`yum` on RHEL 7) with `patch_security_only` and
  `patch_exclude`, and `needs-restarting -r`.
- The report lists them under **Patch by hand**: the updates pending, a reboot pending, and *patch this one by hand*.
  A tile beside *Skipped on purpose* counts them. A dry run lists them the same way.
- They **never fail the job**, also with `site_unreachable_fails: true` (1.74.3). One not reached is listed as
  *not reached - check by hand*. One where sudo is refused is listed as *not checked - sudo refused*.
- The names are matched as in `site_exclude_hosts`. A host in `site_exclude_hosts` is never even read, and is not
  in the report.

To make sure the job **never reboots** a host, set this in `all.yml`:

```yaml
patch_reboot_allowed: false
```

- No reboot, whatever `automatic_restarts`, `patch_reboot` or the survey say.
- The job says so once at its start.
- A patched host that needs a reboot shows *Reboot needed - reboot by hand (patch_reboot_allowed is false)*.
- Leave the `automatic_restarts` question out of the Patch hosts survey: it has no effect then.
- Linux only. Windows patch is unchanged.

### Snapshot before patching

With `patch_snapshot: true`, vCenter takes a snapshot named **`patching`** of each host's VM
**right before that host is patched**: in each batch, the batch's snapshots, then the batch's
updates. The snapshot is taken without memory (the VM keeps running), and its description records
the host, the AAP job, the user and the time. Attach a **VMware vCenter** credential to the
template as well as the Machine one ([VMWARE.md](VMWARE.md)).

```yaml
patch_serial: 10        # 10 hosts at a time
patch_snapshot: true    # a snapshot "patching" of each VM before it is patched
```

**Each host's VM is found first, before any host is patched** (1.70.5: every piece of evidence is weighed):

1. The host variable `vmware_vm_name`: the VM's name in vCenter (when the names differ). Nothing
   else is tried. A `vmware_vm_name` that names no VM is a mistake, never a physical server: that host could not
   be patched (`VM NOT FOUND`).
2. Strong evidence: the host's address among the VM's addresses, or its full name (`web01.yoursite.mil`) as the
   VM's guest host name (VMware Tools) or VM name. One VM with strong evidence wins over any short-name match.
3. Else a VM named like the host (`web01`), then a VM whose guest host name is the host's short name.
4. **Not sure**: strong evidence for two VMs, or a VM whose own guest host name or addresses say it is another machine.
   Both VMs are named: set `vmware_vm_name`.

Since 1.74.0 such a host is **COULD NOT PATCH** and left out, and the others go on. With
`patch_continue_on_failure: false` the job stops here instead, before any host is patched, as before.

### SolarWinds unmanage during patching (1.186.0)

Attach the optional **SolarWinds (manage nodes)** credential (`SOLARWINDS_MANAGE_*`) to **Patch hosts** to silence
SolarWinds alerts while each host is updated and rebooted. Without that credential, the job prints one info line and
skips SolarWinds.

| Variable | Default | Use |
| --- | --- | --- |
| `patch_solarwinds` | `auto` | `auto` uses the attached credential; `false` disables SolarWinds handling. |
| `patch_solarwinds_minutes` | `120` | Unmanage window length in minutes. If the job dies, the window ends by itself. |
| `patch_solarwinds_timeout` | `20` | Maximum seconds per host for SolarWinds calls. |

Safety rules:
- Each host's node is unmanaged right before it is changed/rebooted (never in Check mode / dry runs) and re-managed when
  the host finishes healthy.
- An existing unmanage window is never touched or shortened, before or after.
- Only a window created by this run is re-managed. If the window changed during patching, it is left as it is.
- If a host fails, does not come back, is lost mid-run, or has services down, its node is re-managed at once so
  SolarWinds alerts on it.
- SolarWinds errors are warnings in the report's **SolarWinds** section, never patch failures, and never delay a host
  by more than `patch_solarwinds_timeout` seconds per call (unmanage, re-manage). After three calls without an answer,
  or one refused login, the job leaves SolarWinds alone for the hosts still to come, so a SolarWinds that is down does
  not hold up each host. Credentials are never printed.

**A host whose VM is in no vCenter is a physical server**: it is patched without a snapshot, and
the plan says `NO VM - ... (a physical server: patched without a snapshot)`. Only when every
vCenter was read: a vCenter that could not be read may hold its VM, so then that host is not patched (below).
`patch_snapshot_required: true` leaves such a host out too (every host must be a VM).
`patch_physical: true` (a host variable, 1.70.5) says outright that a server is no VM: it is not looked up, and it
is patched without a snapshot, also with `patch_snapshot_required: true`.

Such a host is **COULD NOT PATCH** and left out, and the others go on (1.74.0). With `patch_continue_on_failure:
false` the job **stops before any host is patched** instead, as before. The last two rows always stop the job.

| The job says | What to do |
|---|---|
| `web01...: no VM by its name, ...` and `A vCenter was not read, so these may be VMs there` | fix that vCenter or its credential (`vmware_vcenters`), or leave the host out of the run (Limit) |
| `web01...: no VM by its name, ...` and `No vCenter has them (physical servers?)` | only with `patch_snapshot_required: true`. A VM: set `vmware_vm_name` for it (in the inventory, on the host). A physical server: leave it out of the run, or set `patch_snapshot_required: false` |
| `web01 matches more than one VM (...)` | set `vmware_vm_name` for it |
| `web01...: which VM it is, is not sure - the evidence points at ...` | set `vmware_vm_name` for it (1.70.5) |
| `web01...: vmware_vm_name is ..., and no VM is named ...` | correct `vmware_vm_name`, or set `patch_physical: true` for a server that is no VM |
| `vmware_protected_vms / vm_snapshot_cleanup_exclude_vms are set` | attach the vCenter credential, or `patch_protected_vm_lookup: false` |
| `... still has the snapshot "patching" from ...` | the last patching's snapshot is still there, older than `patch_snapshot_reuse_hours`. Delete it once that patching is proven, or run with `patch_snapshot_replace: true` (the old one is deleted, a new one taken) |
| `attach a credential of type "VMware vCenter"` | the template has no vCenter credential |

**Run again soon after** (1.1.0) - the job stopped at a host, or was run twice: a snapshot `patching` younger than
`patch_snapshot_reuse_hours` (24) is that patching's own. It is **reused**: no second snapshot, nothing stopped,
and the plan says `reusing the snapshot "patching" from <time> (N h ago)`. A host patched in full by the first run
is up to date now, so it gets neither (rule 0). Older than that: as above (or
`patch_snapshot_replace`). `patch_snapshot_reuse_hours: 0` = never reused, as before 1.1.0.

**Checked again at each host's turn** (1.70.5). A rollout in batches can take hours, so right before a host's snapshot
the job reads its VM and snapshots again:

- the VM's ID now has another name, or is gone: that host is not patched (`NO SNAPSHOT`);
- the snapshot to reuse was deleted meanwhile: a new one is taken;
- the snapshot to reuse is now older than `patch_snapshot_reuse_hours`: that host is not patched (or it is replaced, with
  `patch_snapshot_replace: true`).

A snapshot that fails stops that host: it is **not** patched (`NO SNAPSHOT`), and the others go on
(`patch_continue_on_failure: false`: the rollout stops). The AAP hosts and the other protected groups are never patched, so they get no snapshot
either. A dry run (*Check*) finds the VMs and says which snapshots it would take, but takes none.
The job result shows each host's `snapshot:` line (`took "patching" of VM web01`).

**Protected VMs.** A host on the VMware protected lists (rule 7 above) is skipped - with
`patch_snapshot: true` it shows as `PROTECTED - not patched (...)` in the list of VMs, and its VM
stops nothing (no VM, two VMs, an old snapshot). To patch them **after a snapshot**:

```yaml
patch_snapshot: true
patch_protected_with_snapshot: true            # every protected VM
# patch_protected_with_snapshot: [DB*, app07]  # or only these (host or VM names, * and ?)
```

Such a host is patched only when its VM was found and its own snapshot was taken right before
(a protected host in no vCenter is never patched, physical server or not). The AAP hosts
are never patched, whatever this says.

**Delete the snapshots** once the patching is proven, typically a few days later. A snapshot
left in place keeps growing and slows the VM. Use the snapshot cleanup with
`vm_snapshot_cleanup_name_words: [patching]`: it deletes the `patching` snapshots 5 days or older
(`vm_snapshot_max_age_days`), after an approval ([VMWARE.md](VMWARE.md), "Snapshots"). A VM that
still has one when the next patching starts is not patched in that run, as above.

**All settings** of this job, with their defaults: [patch](VARIABLES_REFERENCE.md#patch).

## Apply approved ACT fix (`playbooks/act_fix_approved.yml`)

The step after an approval in the *Fix with approval (ACT)* workflow. It runs **exactly** the
commands ACT proposed and a person approved, then re-runs the checks that found the problem. It
refuses to run on its own, and skips diagnose-only hosts (`aap_hosts`, `netapp_console_hosts`):
there a person applies the fix by hand. See [ADDING_ACT.md](ADDING_ACT.md).

**All settings** of this job, with their defaults: [site_act](VARIABLES_REFERENCE.md#site_act).

## VMware jobs and reports (`playbooks/vm_*.yml`)

Restart, shut down, snapshot, notes, change VLAN; the secure boot, datastore, snapshot and
alarms reports; the snapshot cleanup; ACT's analysis of the alarms. They work through vCenter:
setup, every report's sections and troubleshooting are in [VMWARE.md](VMWARE.md).

**All settings** of this job, with their defaults: [vmware_vm](VARIABLES_REFERENCE.md#vmware_vm).

## Account lockout (`playbooks/ad_lockout.yml`)

On demand, for the service desk: give it the account (`jdoe`, `CORP\jdoe`, a UPN), or nothing for
every account locked out now. Every DC reads its own bad password count and its Security log; the
report ranks the computers the failed sign-ins came from and says what each one usually is. Setup,
the audit policy it needs, the survey and the unlock are in
[ACTIVE_DIRECTORY.md](ACTIVE_DIRECTORY.md#account-lockout).

| You see | Means | Usually |
|---|---|---|
| `kept trying after the account was locked out` | that computer still has the old password | it locks out again right after an unlock: fix it first |
| `tries about every 5 minutes` | a steady pace: a saved password retrying | a service, a scheduled task, a mapped drive or an application on that computer |
| `is a mail server` | the sign-ins came through Exchange (ActiveSync, Outlook) | a phone with the old password |
| `The DC did not record which computer` | a server signed in for the user | NPS / RADIUS (Wi-Fi, VPN), Exchange / OWA, a web application |
| `has a DISCONNECTED session` (with `ad_lockout_check_sources`) | a Remote Desktop session left open | sign it out (`logoff <id>` on that computer) |
| `No failed sign-in ... the DCs may not audit` | no 4740 / 4771 / 4776 events | the DCs' audit policy, or the Security log rolled over |

**All settings** of this job, with their defaults: [ad_lockout](VARIABLES_REFERENCE.md#ad_lockout).

## Horizon 8 (VDI) (`playbooks/horizon_*.yml`)

The API test, the health and capacity reports, the broken desktops check and its fix after an
approval, user help for the service desk, the disconnected session cleanup, and the golden image
push after an approval. They read the Connection Server's REST API; the account, the templates, the
two workflows and every message are in [HORIZON.md](HORIZON.md).

**All settings** of these jobs, with their defaults: [horizon](VARIABLES_REFERENCE.md#horizon).

## VMware pick lists (`playbooks/vm_pick_refresh.yml`, `vm_snapshot_delete_picked.yml`, `vm_reboot_picked.yml`)

Choose from a list instead of typing VM names: a scheduled refresh writes what may be done right now
- the snapshots the cleanup could delete, the VMs that may be restarted, or only the hung ones (no
heartbeat, or VMware Tools not running) - as the choices of a multiple-select survey question. The
pick jobs find every pick again in vCenter, live, skip what is gone or no longer allowed (with the
reason), and in their workflow plan first, wait for an approval, then do exactly the plan. Never the
AAP server or a protected VM; never more than `vm_pick_max` (20) at once. Setup and limits:
[VMWARE.md](VMWARE.md), "Pick lists".

**All settings** of these jobs (`vm_pick_*`): [vmware_vm](VARIABLES_REFERENCE.md#vmware_vm).

## Windows hosts

Windows has its own playbooks, checks and troubleshooting areas (for example `updates` and
`security` in *Windows troubleshoot*). They are described, with their settings, in
[WINDOWS.md](WINDOWS.md). Settings for them are read the same way as any other:
[VARIABLES.md](VARIABLES.md).

## Not built yet (and why)

| Idea | Why not yet |
|---|---|
| SCAP scan → import into STIG Manager | Needs the same Keycloak client as the POA&M cross-check, plus a decision on SCC vs OpenSCAP content. STIG Manager's own importer (stigman-watcher) is the supported path |
| AAP self-health (job failure rate, execution environment and token age) | Needs an AAP API credential; AAP's own dashboards cover most of it today |
| Container runbooks (image updates with rollback, drift) | Deferred on purpose; *Service watch* covers container outages |
| MariaDB backups, security baseline, password rotation | Out of scope for now: health only, as asked |
