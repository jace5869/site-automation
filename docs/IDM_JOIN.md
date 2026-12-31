# Linux - join IdM

Type a new RHEL 8, 9 or 10 server's full name at launch. AAP can join it before it appears in the
[IdM inventory](IDM_INVENTORY.md). The name exists only for this run and inherits the inventory's
connection defaults. An exact inventory match keeps its own settings.

| What you need once | Each new server |
|---|---|
| An IdM join account, its CA and a separate AAP credential | Set the lower-case full name (server.domain, any domain) and its DNS record. |
| A Linux Machine credential for a local account with sudo | Make sure that account works before the server joins. Enable SSH. |
| An execution environment (EE) that reaches IdM and the clients | Check Python, time sync and access to a repository with ipa-client. |
| The template using your IdM inventory with **Limit empty** | Type the full name, run **Check**, then **Run**. |

**Target Python matters.** RHEL 8 platform Python 3.6 works with ansible-core 2.16. Core 2.17
needs at least Python 3.7, 2.18–2.19 need 3.8, and 2.20–2.22 need 3.9. Choose a compatible EE or
set `ansible_python_interpreter` in the inventory defaults to a suitable installed interpreter.
The job checks Python through the shell before running client modules or changing IdM.

## Once in the IdM web UI

1. As an administrator, open **Identity → Users → Active users → Add**. Enter a login such as
   `svc_join`, first name, last name and an initial password. Click **Add**.
2. Open **IPA Server → Role-Based Access Control → Roles → IT Specialist → Users → Add**.
   Move `svc_join` into the selected list and click **Add**.
3. Sign out. Log in as `svc_join` once, change the initial password when asked and sign out.
   Use the new password in AAP. Keep the read-only inventory account separate.
4. Download the CA from `https://<server>/ipa/config/ca.crt` in a trusted browser. Verify it
   with the IdM administrator before using it.

On 31 December 2026 the real FreeIPA test confirmed that **IT Specialist** could add a host and
set its one-time password. **Enrollment Administrator** could not add a host. IT Specialist also
has other rights. For narrower access, ask the administrator for Host Administrators and, for
group changes, Host Group Administrators.

## Once in AAP

1. Open **Automation Execution → Infrastructure → Credentials → Create credential**. Name it
   **IdM join** and select the [IdM inventory type](IDM_INVENTORY.md#step-4-in-aap-the-credential-type-and-the-credential).
   Enter the server's own name (for example `idm1.corp.example.mil`), login, new password and CA
   in PEM. A blank CA uses the EE trust store.
2. Launch **AAP - set up job templates**. Set `aap_templates_inventory` to the inventory filled
   from IdM. In `aap_templates_credentials`, map `machine` to the local SSH credential and
   `idm_join` to **IdM join**. Set `aap_templates_only` to `["Linux - join IdM"]`. Run setup
   again to refresh the repair list when inventory names change.
3. Under **Templates → Linux - join IdM → Edit**, leave **Limit empty**. Under **Variables**,
   set `idm_join_test_user` to an existing IdM login absent from local accounts (default `admin`).
   The example server gives domain `corp.example.mil` and realm `CORP.EXAMPLE.MIL`.
   Override either if needed.
4. Optional immediate sync requires the **Red Hat Ansible Automation Platform** credential
   mapped as `aap` with permission to update the inventory source. Set `idm_join_sync_inventory`
   to true. The job starts the unique project source for `inventories/idm/idm.yml` in this job's
   inventory once after successful joins. It never writes individual hosts to AAP. A missed sync
   leaves the join successful. For an internal AAP CA, set `report_history_aap_ca_path` to
   the CA file in the EE.

## Each run

1. Launch **Linux - join IdM** with job type **Check**. Enter one or more full names separated
   by commas or new lines, for example `app01.corp.example.mil`. For repairs, select existing
   names in the second question. Use either or both. Wildcards are refused.
2. Supply any existing IdM host groups separated by commas. Review DNS, SSH, login, sudo, time,
   ports, repository, FIPS and crypto policy results. Check makes no IdM login or API request.
   It cannot confirm permissions or group names. DNF may refresh repository metadata in Check mode.
3. Launch with **Run** and the same answers. Keep **Join again** at **no** for new hosts.
   **Yes** authorizes replacing a staged password or removing a broken or unfinished same-realm
   installation. This can interrupt logins. A healthy, complete host stays unchanged, including
   its groups. Another realm always stops.
4. It appears in AAP at the next sync of the IdM inventory. For a manual sync, open
   **Infrastructure → Inventories → your inventory → Sources** and click **Sync** on the IdM source.

Run installs `ipa-client`, creates homes on first login and leaves chrony alone. Dynamic DNS and
SSHFP updates are off by default. FreeIPA may still attempt a one-time address registration.
Only the EE uses the service password. It verifies HTTPS and supplies the public CA to the client.
The one-time password is passed to the unattended installer in its arguments. It may appear in
the process list and audit records. The job requests it just before use and tries to invalidate
an unused password on failure. A successful enrollment consumes it.

## Troubleshooting

The job prints a code and a fix. Check the client log at `/var/log/ipaclient-install.log`.
After an IdM API attempt, failure diagnostics read matching minutes of the inventory server's KDC, HTTP and Directory
Server logs. **On the IdM server** shows filtered lines or a note if access failed. **Ask ACT**
includes the same evidence. The inventory name defaults to the IdM server's full name. Set
`idm_join_server_inventory_name` to its inventory alias or to an empty string to switch this off.

The job removes only memberships it added. If proof fails or the installer requests cleanup,
it can uninstall the new client. An identity-only failure or a verified join with a later installer
error preserves the client. It leaves packages and the named host entry in place.
It cannot restore a previous broken enrollment. Check any reported cleanup failure before retrying.

### SA-IDMJ-01
Enter lower-case full names (server.domain, any domain) or pick exact inventory names. IP addresses
and names with an all-digit final label are refused. Run template setup again if a name has changed.

### SA-IDMJ-02
Set the machine's full lower-case name, for example `app01.corp.example.mil`.

### SA-IDMJ-03
Check the host identity, IPA configuration, keytab, realmd and SSSD. Resolve conflicting membership separately.
Kerberos realm names must match exactly, including case. DNS comparisons ignore case.

### SA-IDMJ-04
Check the domain, uppercase realm, login and comma-separated group names.

### SA-IDMJ-05
Check the server name and DNS from the client and EE. With no server setting, set the domain.
The EE then needs `dig` and an LDAP SRV record in that domain.

### SA-IDMJ-06
Open the listed TCP ports from the client to the server (443, 88, 464, 389 and 636).

### SA-IDMJ-07
Check the IdM web service's Date header and chrony. The difference must be under 300 seconds.

### SA-IDMJ-08
Enable the local repository that provides ipa-client. Check that the host can read its metadata.

### SA-IDMJ-09
Check SSSD and the test user first. IdM will refuse a password on an enrolled host.
If the keytab was lost, verify ownership in **Identity → Hosts** before asking the administrator to
select **Actions → Unprovision** on the stale enrollment. Unprovisioning can revoke services and certificates. The job never does that automatically.

### SA-IDMJ-10
Check the credential, first login, lockout, CA and server name. A redirect or missing session stops the job.

### SA-IDMJ-11
Check the named operation, role and groups. For missing DNS, add an A or AAAA record.
Only if the site permits it, set `idm_join_allow_missing_dns: true` to retry that specific error.

### SA-IDMJ-12
Check package access, free space, sudo and the result of removing a broken client.

### SA-IDMJ-13
Check the installer log for CA, Kerberos or policy errors. Check for an unused password on the host entry.

### SA-IDMJ-14
Check `/etc/ipa/default.conf`, the host keytab, SSSD and the IdM test login shown in the job output.

### SA-IDMJ-15
The test user is local or cannot be found through SSSD. Check `idm_join_test_user` against
**Identity → Users → Active users** and the client's `/etc/passwd`. Choose an IdM-only login.
A working keytab and active SSSD rule out repair for a failed lookup alone.

### SA-IDMJ-16
An unused host password exists. Check who staged it under **Identity → Hosts** before authorizing
replacement with **Join again**.

### SA-IDMJ-17
The client joined, but a later installer step failed. Read the named error, check the service or
package and correct the cause. The job saves the step in `/var/lib/site-automation-idm-join.pending`.
The job also saves it when the keytab and SSSD work but the test login is missing.
A later launch reports it even when the four checks pass. Use **Join again** after checking the
impact. A clean installation and successful checks clear the marker.

### SA-IDMJ-18
The target Python cannot run this EE's modules. Check the interpreter path and version. For stock
RHEL 8 Python 3.6 use a core 2.16 EE or configure a newer interpreter before launching.

### SA-IDMJ-19
The Limit hides a selected name. Clear it on the template and at launch. A Limit that matches
nothing at all can stop Ansible before the playbook starts.

### SA-IDMJ-20
The EE cannot resolve the host. Check the spelling and forward DNS in the execution environment.

### SA-IDMJ-21
SSH did not answer. Check the configured port, sshd and firewall access from the EE.

### SA-IDMJ-22
SSH answered but login failed. Verify the host key and the Machine credential's local user and key
or password. An IdM-only user cannot log in before enrollment.

### SA-IDMJ-23
The login cannot become root. Check sudo policy and the Machine credential's privilege escalation settings.

### SA-IDMJ-24
The connection to the server was lost during the join. The EE tries to invalidate any unused
password it issued. Check SSH, the client installer log and the host entry in IdM, then run again
with **Join again = yes**. Other servers in the job continue.
