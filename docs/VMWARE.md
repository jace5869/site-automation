# VMware jobs (vCenter)

Small jobs for virtual machines, done through vCenter (they replace the vCenter runbooks of
System Center Orchestrator):

| Job template | Playbook | What it does |
|---|---|---|
| VM - restart | `playbooks/vm_reboot.yml` | restarts VMs. `guest` (default): the operating system restarts itself through VMware Tools. `hard`: a reset, like the reset button |
| VM - shut down | `playbooks/vm_shutdown.yml` | shuts VMs down and waits until they are off. `guest` (default) through VMware Tools; `hard`: power off at once |
| VM - snapshot | `playbooks/vm_snapshot.yml` | takes a snapshot **without memory** (the disks only). The AAP job number and user go into its description |
| VM - delete snapshot | `playbooks/vm_snapshot_delete.yml` | deletes one snapshot by its exact name, or every snapshot of the VM. Lists what the VM has first |
| VM - notes | `playbooks/vm_notes.yml` | edits the VM's Notes in vCenter: append a line (with date and user), replace, or clear. Prints the old notes |
| VM - change VLAN | `playbooks/vm_vlan.yml` | moves one network adapter to another port group (VLAN). The VM's other adapters are not touched |
| VM - secure boot report | `playbooks/vm_secure_boot_report.yml` | read-only: every VM's firmware and secure boot. Lists BIOS VMs and EFI VMs with secure boot off separately |
| VM - datastore report | `playbooks/vm_datastore_report.yml` | read-only: every datastore's capacity, free space, used and provisioned %; the ones at 85 / 90 % used listed apart |
| VM - inventory report | `playbooks/vm_inventory_report.yml` | read-only: every VM of every vCenter, by vCenter and folder - power, the ESXi host it runs on, cluster, guest OS, IP address, vCPUs, memory - and the count; the VMs without encryption, EFI or a vTPM; the hardware versions and VMware Tools; the email attaches every VM as an Excel workbook ("The VM inventory report") |
| VM - VMware Tools inventory | `playbooks/vm_tools_report.yml` | read-only: every VM's VMware Tools version and status (current, upgrade available, not installed, not running, guest managed), hardware version and guest OS, by vCenter and folder; the Tools versions, hardware versions and guest OSes in use with how many VMs each; the email attaches every VM as an Excel workbook ("The VMware Tools inventory") |
| VM - import Aria history | `playbooks/vm_aria_import.yml` | [Check or import Aria history](#vm-history-from-aria-operations) for right-sizing. |
| VM - collect performance | `playbooks/vm_metrics_collect.yml` | [Keep VM samples](#vm-performance-history) twice daily in the report database. Reads vCenter only. |
| VM - right-sizing report | `playbooks/vm_rightsizing_report.yml` | read-only: every powered-on VM's vCPUs and memory next to what vCenter's statistics say it used (stored five-minute values or vCenter averages, plus the year's busiest days) - too big, about right or too small, with a suggested size and how sure it is (High, Medium, Low); memory the host took back, guest disks nearly full; optional ACT review. Suggestions only ("The VM right-sizing report") |
| VMware - version report | `playbooks/vmware_version_report.yml` | read-only: the version and build of each vCenter and every ESXi host, the builds in use and how many hosts run each, the hosts by vCenter and cluster; amber when a host is newer than its vCenter; the email attaches every host as an Excel workbook ("The VMware version report") |
| VMware - hardware inventory | `playbooks/vmware_hardware_report.yml` | read-only: every ESXi host's vendor, model, serial number, BIOS version and date, CPUs, memory, ESXi build, image profile, NICs and storage adapters with their drivers, the drivers and firmware its hardware status shows, and every VIB; the models in use with their BIOS versions; the email attaches all of it as an Excel workbook ("The VMware hardware inventory") |
| VM - snapshot report | `playbooks/vm_snapshot_report.yml` | read-only: every snapshot of every VM - name, when taken and by whom, age, size, folder - oldest first; the ones 5 days or older listed apart |
| VM - snapshot cleanup | `playbooks/vm_snapshot_cleanup.yml` | deletes the snapshots 5 days or older - never "keep" ones, excluded VMs, datacenters or clusters, the AAP server or ones over 1 TB; or only the patching snapshots (`vm_snapshot_cleanup_name_words`) - then reports what it deleted. Best run in the workflow below, after an approval |
| VM - refresh the pick lists | `playbooks/vm_pick_refresh.yml` | on a schedule, read-only in vCenter: writes what may be done right now - the snapshots that may be deleted, the VMs that may be restarted (or only the hung ones) - as the choices of a question in the survey of the templates below ("Pick lists") |
| VM - delete picked snapshots | `playbooks/vm_snapshot_delete_picked.yml` | deletes the snapshots picked in the survey, each checked again live; in its workflow: plan, approval, then exactly the plan |
| VM - restart picked VMs | `playbooks/vm_reboot_picked.yml` | restarts the VMs picked in the survey (`guest` or `hard`), each checked again live - never the AAP server; in its workflow: plan, approval, then exactly the plan |
| VM - health report | `playbooks/vm_health_report.yml` | read-only: every datacenter, cluster and host of every vCenter - vSphere HA and DRS working or not (HA agents, failover capacity, DRS recommendations and faults, vCLS retreat mode), hosts not connected or in maintenance, hardware sensors not green, hosts that need a restart, CPU and memory used, configuration issues and alarms - coloured, with what to do for each problem |
| VM - alarms report | `playbooks/vm_alarm_report.yml` | read-only: the triggered alarms on vCenter, datacenters, clusters and hosts; the alarms that fired in the last 24 hours (also the ones that cleared since); hosts not connected; the last 24 hours' failed logins, VM shutdowns / HA restarts and other errors and warnings; configuration issues - coloured by severity |
| VM - alarms ACT analysis | `playbooks/vm_alarm_act_analysis.yml` | read-only: the same problems, with ACT's likely cause, fix and confidence for each. ACT runs on the AAP side, never on the hosts |
| VM - ask a question | `playbooks/vm_ask.yml` | read-only: a question in plain words (*all VMs with dbv in the name*, *VMs on datastores under 10% free*, *hosts in maintenance mode*) - GenAI turns it into a query the job checks against a whitelist, the job reads every vCenter and answers, joins of VMs, hosts, clusters, datastores, snapshots, alarms, virtual disks and guest drives included; power, last restart, last vMotion, disk sizes and free space. A question that asks for a change is refused. [VM_ASK.md](VM_ASK.md) |
| VM - outage watch | `playbooks/vm_outage_watch.yml` | every 5 to 15 minutes, read-only: is something down or hung right now - a host not responding, an HA agent isolated, a datastore not accessible, all paths down, an HA restart or failure, a VM waiting on a question, a hung VM (no heartbeat AND no answer on the network). One line when clean; a report, a ServiceNow incident and a red job when not. Restarts nothing (phase 1). [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md) |
| VM - vCenter log analysis | `playbooks/vm_log_analysis.yml` | read-only: vCenter's own log and each ESXi host's (hostd, vmkernel, vpxa), read through vCenter's API - no SSH - grouped into patterns across hosts, with ACT's likely cause, fix and confidence for each ([LOG_ANALYSIS.md](LOG_ANALYSIS.md)) |
| VM - capacity planning | `playbooks/vm_capacity_report.yml` | read-only: overall and per cluster - CPU, memory (also with a host down), vCPUs per core, VMs that still fit, hosts recommended, datastores - with growth from vCenter's own history and the days until each limit; optionally GenAI's estimate next to it |
| VM - deploy from ServiceNow ticket | `playbooks/vm_deploy_from_ticket.yml` | builds the VM - or VMs, one per name - a ServiceNow ticket asks for, from a template - checked against your rules, placed by site, name rule or free room, the result on the ticket. Best run in its workflow (propose, approval, build) |
| VM - deploy settings finder | `playbooks/vm_deploy_inventory.yml` | read-only: every vCenter's datacenters, clusters, templates, datastores, folders and networks, by the names the deploy's settings use - with the lines to paste into the deploy template's Variables |
| VM - pick up deploy tickets | `playbooks/vm_deploy_poll.yml` | on a schedule: finds new VM request tickets in ServiceNow and starts the deploy workflow for each. Builds nothing itself; the approval stays |
| VM - VMs created report | `playbooks/vm_created_report.yml` | read-only: how many VMs were created in the last 7 days and each one - when, by whom, how (cloned, deployed from a template, new), the ticket when the AAP deploy built it, where, its size - by person and by day, and the ones created and deleted since. Schedule it weekly (e.g. Fridays at noon) |
| ESXi - security settings | `playbooks/esxi_security.yml` | on every ESXi host: SSH off, the shell timeouts at 600 s, lockdown mode normal; the vCenter appliance's SSH Login, DCUI, Console CLI and Bash Shell when set (`esxi_security_vcsa_*`). Changes only what differs, so it can run every night and puts back whatever drifted |
| ESXi - network check | `playbooks/esxi_network_check.yml` | read-only: every host's VMkernel adapters and MTUs; vmkping between the hosts of each cluster on the vMotion network, full size with don't fragment (jumbo frames proven end to end); pings to targets you name; the storage latency each host sees. No VM is moved ("The ESXi network check") |
| VMware - certificate report | `playbooks/vmware_cert_report.yml` | read-only: every certificate of vCenter and its ESXi hosts, soonest expiry first, and for each one due what the renewal would do. Never ServiceNow, never a CSR |
| VMware - certificate mode history | `playbooks/vmware_cert_mode_history.yml` | read-only: shows each vCenter's current `vpxd.certmgmt.mode`, retained `OptionManager.updateValues` tasks and `certmgmt` events, `vpxd` DiagnosticManager log matches (evidence only, no SSH), and ESXi host cert issuers and not-before dates |
| VMware - certificate renewal | `playbooks/vmware_cert_renew.yml` | the certificates of vCenter and every ESXi host: each one that expires within 30 days gets a ServiceNow incident, and a CSR - made where its key stays, by vCenter or the host - attached to it with what to do next. The days can be raised to try it on certificates years from expiring |
| VMware - certificate request | `playbooks/vmware_cert_request.yml` | on demand, for the vCenters and hosts you name: optionally enters maintenance mode (vSAN-aware, never powers off VMs), generates a CSR where the key stays, and orders via ServiceNow, emails the `.csr`, and/or saves `<host>/<host>.csr` + `request.json` to a directory/SMB share |
| VMware - certificate install - check / approved | `playbooks/vmware_cert_install_check.yml`, `vmware_cert_install_approved.yml` | verifies the PKI-issued certificate from ServiceNow (`RITM`) or a directory/SMB share (public key vs CSR, SAN/CN, expiry, DoD CA chain), installs it after approval, checks the served TLS fingerprint, and exits maintenance mode when healthy |

They run on the AAP side and talk to vCenter. They never log in to the VMs.

**Never the AAP server.** Restart, shut down and VLAN change refuse the AAP server's VM. A job
would cut off the system running it, and AAP must never be restarted from AAP. The VM is
recognised by its name, its guest host name or its IP address, matched against the hosts in your
inventory groups `aap` and `aap_hosts`. If the template's inventory has no such group and you
have not named the AAP VM (below), these three jobs refuse to run at all. Snapshots, notes and the
report are allowed on every VM, since they do not stop it.

## Before you start

### 1. The execution environment must have the VMware collection

The jobs use Red Hat's certified collection `vmware.vmware` (2.11 or later) and its Python
libraries (pyVmomi and the vSphere Automation SDK). Find out whether your execution environment
(EE) has them. On the AAP server, as the user AAP runs as:

```
podman images | grep -i ee-
podman run --rm <the EE image your templates use> ansible-galaxy collection list vmware.vmware
podman run --rm <the EE image your templates use> python3 -c "import pyVmomi, vmware.vapi; print('ok')"
```

- **Both answer:** nothing to do.
- **Not there:** build an EE that has it, with `ansible-builder`. Start from your AAP version's
  `ee-minimal` image, and pull the collection from your Private Automation Hub when the network is
  air-gapped. ansible-builder reads the collection's Python requirements by itself:

  ```yaml
  # execution-environment.yml
  version: 3
  images:
    base_image:
      name: registry.redhat.io/ansible-automation-platform-27/ee-minimal-rhel9:latest
  dependencies:
    galaxy:
      collections:
        - name: vmware.vmware
  ```

  Then in AAP: **Execution Environments > Add** (the image you pushed). Pick it on the VM templates.
  The all-in-one EE has it, with everything else: [EXECUTION_ENVIRONMENT.md](EXECUTION_ENVIRONMENT.md).

Do **not** add a `collections/requirements.yml` to this repository for it. AAP would then try to
download from Galaxy on every project sync, and on an air-gapped network every sync would fail.

vCenter 7 or 8 is needed: the jobs also use vCenter's REST API.

### 2. A vCenter account for AAP

A service account with a vCenter role that has only what the jobs need:

| Job | vCenter privileges |
|---|---|
| restart | Virtual machine > Interaction > Reset |
| shut down | Virtual machine > Interaction > Power off |
| snapshot / delete snapshot | Virtual machine > Snapshot management > Create snapshot / Remove snapshot |
| notes | Virtual machine > Change configuration > Set annotation |
| change VLAN | Virtual machine > Change configuration > Modify device settings, and Network > Assign network on the port groups |
| ESXi network check (the pings) | Host > CIM > CIM interaction, on the hosts: the pings run as esxcli on each host through vCenter. Without it the report says so once, and still shows the adapters and the storage latency |
| ESXi security settings | Host > Configuration > Security profile and firewall (the SSH service), Advanced settings (the timeouts), Change settings (lockdown mode and its exception users). If one is missing, the job's error names it (e.g. `lacks the privilege Host.Config.Settings`) |
| ESXi security settings: the vCenter appliance's access (`esxi_security_vcsa_*`, since 0.68.0) | the account in the single sign-on group **SystemConfiguration.Administrators** (Administration > Single Sign On > Users and Groups > Groups > SystemConfiguration.Administrators > Add members); administrator@vsphere.local is in it. Without it vCenter answers 403 and the job says so |
| certificate renewal: an ESXi host's CSR | Certificates > Manage certificates, on the hosts. If it is missing, the job's error names it |
| certificate renewal: vCenter's CSR | Certificate Management (`CertificateManagement.Manage` and `CertificateManagement.Administer`), in a role given as a **Global Permission** - or the account in the single sign-on group **CAAdmins** (Administration > Single Sign On > Users and Groups > Groups > CAAdmins > Add members), as the vSphere Client's own CSR needs; administrator@vsphere.local has it |
| certificate install (since 0.71.0): a host's certificate, the CA chain in vCenter's trusted roots, vCenter's own | Certificates > Manage certificates (and Host > Configuration > Connection, to reconnect a host vCenter lost), on the hosts; Certificate Management (`CertificateManagement.Manage` and `CertificateManagement.Administer`) as a **Global Permission**, or the account in **CAAdmins** - for the trusted roots and the Machine SSL certificate. administrator@vsphere.local has them all |
| all (to read), and the alarms report | Read-only, which every vCenter role includes |

Give it the role on the folders or clusters of the VMs these jobs may touch, and nowhere else.

### 3. The credential

AAP: **Credentials > Add**, type **VMware vCenter**: vCenter Host (its name, e.g.
`vcsa01.yoursite.mil`), Username, Password. It hands the jobs `VMWARE_HOST`, `VMWARE_USER` and
`VMWARE_PASSWORD`. Nothing about vCenter goes in Git.

**vCenter's certificate:** the jobs check it. If the EE does not trust your CA, a job fails with
`certificate verify failed`. The right fix is to add your CA to the EE. Until then,
`vmware_validate_certs: false` turns the check off, in the template's Variables (not
recommended).

**Several vCenters:** the reports (alarms, datastores, snapshots and their cleanup, capacity
planning) and the ESXi security settings read **every vCenter in one job, into one report**: keep
one VMware vCenter credential and list the vCenters in `vmware_vcenters` (see "Several vCenters, one
report" below). The jobs that act on VMs by name (restart, shut down, snapshot, notes, VLAN, secure
boot) still use the credential's vCenter only: for a VM in another vCenter, use a second credential
with that vCenter's address, or tick **Prompt on launch** for Credentials and pick it at launch.

### 5. Several vCenters, one report

With two or more vCenters (for example in Enhanced Linked Mode, as one tree in the vSphere Client),
list them all in `playbooks/group_vars/all.yml` (for every job) or in a template's Variables:

```yaml
vmware_vcenters: [vc01.yoursite.mil, vc02.yoursite.mil]
```

- **One credential** is enough: the jobs log in to every vCenter with its user name and password.
  In Enhanced Linked Mode the vCenters share single sign-on, so the same account works on all of
  them. Give its role as a **Global Permission** (vSphere Client: **Administration > Access Control
  > Global Permissions**), or on each vCenter's root with **Propagate to children**.
- The credential's own vCenter is always read. Listing it again (or by another name, its IP) is
  fine: each vCenter is read once. vCenter's own instance UUID tells after the login, so a short
  name in the credential and the FQDN in `vmware_vcenters` are one vCenter: the name read first
  (the credential's) is kept and the job says `vc01.yoursite.mil is the same vCenter as vc01 -
  read once`. This holds for the reports, the ESXi jobs over SSH and host maintenance
  (since 1.159.2 for the last two; before, the ESXi CSR stopped with SA-VMCERT-20 "2 hosts named
  ..."). The VM deploy, the single sign-on report and the appliance access job (REST only) still
  read such a vCenter twice: list it once there.
- A vCenter on another port: `vc03.yoursite.mil:8443`.
- **The report:** one email for all. The **Datacenter** column says which vCenter
  (`vc02 / DC1`); the footer lists the vCenters read. A cluster or datastore name that exists in
  two places is shown with its vCenter and datacenter, e.g. `PROD (vc02 / DC1)`, and never added
  together.
- **A vCenter that cannot be read** (down, a firewall, a refused login) does not stop the others: the
  report covers the others, lists it in red on top ("vCenters not read") and its title ends with
  "- 1 vCenter(s) not read". The job stays **green**: the report completed
  (`vmware_vcenter_fail_unread: true` makes it fail, e.g. for a workflow's failure path).
- **Snapshot cleanup:** each snapshot is deleted on its own vCenter. A VM's ID repeats in every
  vCenter (both have a `vm-42`), so the report hands the cleanup the vCenter with each snapshot,
  and the cleanup deletes only that one.
- The ESXi security settings set the hosts of every vCenter listed.

[Resize VMs](VM_RESIZE.md) uses these same vCenters and the protected list below.
Workflow 55 requires permission to change CPU or memory and, for guest shutdowns, to
shut down and start the VM. The right-sizing report alone remains read-only in vCenter.

### 4. Name the AAP VM (and vCenter's)

In your `playbooks/group_vars/all.yml`:

```yaml
vmware_protected_vms: [AAP01, VCSA01]      # the exact VM names in vCenter
```

This covers the case where the AAP VM's name differs from its host name and VMware Tools is not
running, so neither the guest host name nor the IP is known. More groups to refuse:
`vmware_protected_groups: [aap, aap_hosts, my_group]` (aap and aap_hosts are always refused anyway).
Given as text (a survey, an extra variable), both are names separated by commas or line breaks - not
spaces: `File Server 01, VCSA01` is two VMs, `dcs` one group. The same list holds for restart, shut
down, VLAN change, the snapshot cleanup and the snapshot pick list; each of them is refused when the
inventory has no `aap` (or `aap_hosts`) group and `vmware_protected_vms` is empty.

**A name that matches no VM is said.** A typo in `vmware_protected_vms` protects nothing. Restart, shut down, VLAN
change and the snapshot cleanup read every VM's name in each vCenter they use (one read per vCenter). Each
protected name, or pattern, that matches none is a warning line (`WARNING: ...`) in the job's output and on top of
its report:

```
Protected name matches no VM: VCSA1 - check the spelling
Excluded name matches no VM (vm_snapshot_cleanup_exclude_vms): NOPE01 - check the spelling
Protected group not in this inventory: dcs (vmware_protected_groups) - check the spelling
```

It never fails the job and never changes what it does. When the names cannot be read, it says *Could not check the
protected names* once. `vmware_protected_check: false` turns the check off.

**How a list written as text is read** (a survey, an extra variable; a YAML list is used as it is): names are separated
by commas, semicolons, tabs or line breaks - never spaces. A list as YAML or JSON writes it (`[AAP01, VCSA01]`,
`- AAP01` lines) gives its names; a quoted name is one name, its commas too (`"Server, Main"`), curly quotes from Word,
Outlook or Teams as well; a pattern's brackets stay in it (`vm[0-9]*`), and `[Test] VM01` is a name that matches
itself. A `#` is part of a name (`Build #3`); only a line that starts with `#` is left out. A name with a `;` is also
read whole (a VM's name may have one). A `[` that is not closed on its line is a plain character: the names after it
are still read one by one (`vm[0-9*, AAP01` gives `vm[0-9*` and `AAP01`). And every name 1.22.0 read from the same
text still counts, beside the names read the new way - a text is never read as fewer names than before; the warnings
above name only the names as you wrote them.

## Which VMs a job acts on

You type them. Every job (except the report) asks for **VM names**, one per line: one VM, or
several. These are the names as vCenter shows them in its inventory. They are exact, upper/lower
case included, with no wildcards.

The job runs on the AAP server and asks vCenter for each name. It does **not** use the template's
inventory hosts or a Limit to choose VMs; it uses the inventory only to recognise the AAP server.
So a VM does not have to be in any AAP inventory to be restarted or snapshotted.

- Names that do not exist, or exist twice in vCenter, stop the job before anything is done.
- With several VMs, every check is done for all of them first. If one is refused (the AAP server, no
  VMware Tools for a clean restart), nothing is done to any of them.
- Several VMs are handled in the order given. Restarts are requested one right after the other,
  without waiting for each to come back up, so restart the members of a cluster (two database
  nodes, for example) in separate runs. A shutdown waits for each VM to be off before the next.

## The templates

Make one job template per job:

- **Inventory:** your Linux inventory, the one with the group `aap`. The jobs need it for the AAP
  check; they run nothing on its hosts.
- **Credentials:** the VMware vCenter credential.
- **Playbook:** one of the files in the table at the top.
- **Execution environment:** the one with `vmware.vmware`.
- **Limit:** leave it **empty** and do **not** prompt for it. These jobs run on the AAP side
  (`localhost`); a Limit, or a workflow's Limit, would make them skip without doing anything.
- **Job type:** tick **Prompt on launch** if you want dry runs. As **Check**, every job says what it
  would do and changes nothing.

Surveys (**Survey > Add**, then switch the survey **on**):

| Template | Question (variable) | Type | Default / choices |
|---|---|---|---|
| all but the report | VM names, one per line (`vm_names`) | Textarea, required | |
| restart, shut down | How (`vm_power_mode`) | Multiple choice | `guest`, `hard`; default `guest` |
| snapshot | Snapshot name (`vm_snapshot_name`) | Text, optional | empty = `aap-<date>-<time>` |
| snapshot | Why / change number (`vm_snapshot_description`) | Text | |
| delete snapshot | Snapshot name (`vm_snapshot_name`) | Text | |
| delete snapshot | Delete ALL snapshots (`vm_snapshot_delete_all`) | Multiple choice | `false`, `true`; default `false` |
| notes | Text (`vm_notes`) | Textarea | |
| notes | How (`vm_notes_mode`) | Multiple choice | `append`, `replace`, `clear`; default `append` |
| change VLAN | Network adapter number (`vm_nic`) | Integer | `1` |
| change VLAN | Port group (`vm_portgroup`) | Text, required | its name as vCenter shows it |
| any (optional) | Email the result to (`report_email_to`) | Text, not required | empty = no email ("Email the report" below) |

The secure boot and datastore reports need no survey. Schedule them weekly with `report_email_to`
in their Variables. They stay green when they find VMs or datastores to fix - the report and
email say which; `vm_secure_boot_fail: true` / `vm_datastore_fail: true` mark the job failed
instead, for a notification on failure (the *ServiceNow tickets* job does not take these reports'
results). `vm_secure_boot_folder` limits the secure boot report
to one vCenter folder; `vmware_datacenter` limits either report to one datacenter;
`vm_datastore_warn_pct` / `vm_datastore_crit_pct` (85 / 90) set the datastore thresholds.

### The VM inventory report

*VM - inventory report* (`playbooks/vm_inventory_report.yml`) lists every VM of every vCenter (`vmware_vcenters`;
`vmware_datacenter` for one datacenter) - no survey, read-only. At the top, the counts: VMs, powered on, powered off,
folders, ESXi hosts, vCenters - and how many VMs are **not encrypted**, **without EFI** and **without vTPM**. Then:

- **VMs without encryption, EFI or vTPM** - one row per VM that lacks any of the three, the most missing first:
  Encrypted, Firmware (EFI or BIOS), Secure Boot and vTPM as chips (a word and its mark - a check for OK, ! for missing - never
  colour alone), then its vCenter, folder, power, guest OS and hardware version. *Encrypted* is VM Encryption (vCenter's
  `config.keyId`: a key from a key provider); *Secure Boot* needs EFI (`config.bootOptions.efiSecureBootEnabled`); the
  vTPM is vCenter's `summary.config.tpmPresent`, or - a vCenter older than 6.7 - a Virtual TPM among the VM's devices
  (read only for those VMs). A vTPM vCenter could not tell shows `?` and is not counted.
- **Hardware versions and Tools** - how many VMs have each virtual hardware version (`vmx-21` shown as 21, with the
  oldest ESXi that runs it) and each VMware Tools status: current, upgrade available, unsupported, not installed, not
  running (a powered-on VM whose Tools do not run), guest managed (open-vm-tools, updated with the OS).
- **VMware Tools to upgrade or not running** - the powered-on VMs whose Tools need an upgrade, are not supported, not
  installed or not running, with the Tools version (`12.3.5`, from vCenter's number for it).
- a table per vCenter and folder (`vc01 - DC1 / Linux / Web`, as vSphere's *VMs and Templates* view shows it; a VM in
  no folder under `DC1 (no folder)`), each VM with its power state, the ESXi host it runs on, cluster, guest OS, IP
  address, vCPUs and memory.

**On the report website** the VM tables also have Encrypted, Firmware, Secure Boot, vTPM, hardware version, Tools status
and Tools version - short headers (`Enc`, `EFI`, `SB`, `vTPM`, `HW`, `Tools`, `Tools ver.`; the full name when you point
at one, in the Columns menu and on a phone's cards), the ESXi host by its short name. **Columns** above each table hides
any of them; the choice is kept in your browser for every VM table, this report and the next.
`vm_inventory_hidden_columns` starts some hidden (Secure Boot and Tools version: the tables then fit a 1366 px laptop
screen beside the sections list); the Columns menu still lists them. An email cannot hide columns: its VM tables keep the
lean list above, and the new fields are in its sections and the workbook. (The website's other looks - `report_web_theme`
standard, command, portal, glass - have no Columns menu and show the email's tables.)

The email attaches every VM as an Excel workbook, `vm-inventory-report_2026-10-27.xlsx`: one sheet, a line per VM
with its vCenter, datacenter and folder too, and Encrypted, Key provider, Encrypted vMotion (`disabled`,
`opportunistic`, `required` - in the workbook only), Firmware, Secure Boot, vTPM, Hardware version, Compatible with,
VMware Tools, Tools version and Tools running - to sort and filter. Schedule it weekly with `report_email_to` on its
Variables; on the report website it is on the VMware tab.

| Setting | Default | |
|---|---|---|
| `vm_inventory_templates` | `false` | `true` = templates counted and listed as VMs (else left out, their number in the subtitle) |
| `vm_inventory_by_folder` | `true` | `false` = one table of every VM, with vCenter and folder columns |
| `vm_inventory_max_rows` | `2000` | VMs listed in the email and on the page at most (2000 make an email of about 2.5 MB) - the workbook always has every VM |
| `vm_inventory_xlsx` | `true` | `false` = no workbook attached |
| `vm_inventory_security` | `true` | read each VM's encryption, Secure Boot and vTPM: the section, its three counts, the website's columns and the workbook's (`false`: not read - the firmware, hardware version and Tools still are) |
| `vm_inventory_security_skip_templates` | `true` | templates left out of that section and its counts (when `vm_inventory_templates` lists them) |
| `vm_inventory_security_skip_off` | `false` | `true` = powered-off VMs left out of that section and its counts |
| `vm_inventory_hidden_columns` | `[SB, Tools ver.]` | the website's VM tables: these columns start hidden - a header or its full name (`Secure Boot`), any column (`Cluster`); a list, or text with commas. `[]` = all shown |

Green unless a vCenter could not be read (it is then listed in red on top, its VMs not counted): the counts of VMs
without encryption, EFI or a vTPM are **Low** (worth knowing, nothing to do now: the tile says "Low"), never a warning. The counts are also the job artifact
`vm_inventory`. The account needs nothing more than for the rest of the report (Read-only on the VMs): VM Encryption's
key ID, the boot options and the vTPM are read with the VM's other properties.

### The VMware Tools inventory

*VM - VMware Tools inventory* (`playbooks/vm_tools_report.yml`) lists every VM of every vCenter (`vmware_vcenters`;
`vmware_datacenter` for one datacenter) with its **VMware Tools version**, **hardware version** and **guest OS**, by
vCenter and **folder** - no survey, read-only; the read-only vCenter account is enough. At the top, the counts: VMs,
Tools current, upgrade available, guest managed, no Tools, not running, not supported, how many Tools and hardware
versions. Then:

- **To look at** - powered-on VMs with no VMware Tools, Tools not running, or a Tools version vCenter does not support
  on the host the VM runs on (too old, too new, or one with a known problem);
- **VMware Tools versions** - each version (`12.3.5`), how many VMs run it and how many are on, what vCenter says of
  it (current, upgrade available ...) and how it was installed (open-vm-tools, MSI on Windows);
- **Hardware versions** - each virtual hardware version (`vmx-21`), the oldest ESXi that runs it
  (`ESXi 8.0 U2 and later`), how many VMs;
- **Guest OS** - each guest OS with the Tools and hardware versions its VMs have;
- a table per vCenter and folder (`vc01 - DC1 / Linux / Web`, as in the VM inventory report), each VM with its power
  state, guest OS, Tools version, Tools status and hardware version; an upgrade available is Low (the cell says
  `upgrade available - Low`), a VM to look at in amber.

**Tools status** is vCenter's own verdict for the ESXi host the VM runs on (`guest.toolsVersionStatus2`): *current*,
*upgrade available*, *too old (not supported)* ... The report keeps no list of versions of its own. **Guest managed**:
open-vm-tools installed from the guest's OS (RHEL, most Linux) - it is updated with the OS (`dnf update`), not from
vCenter, and vCenter does not judge its version. The **guest OS** is the one VMware Tools reports (`Red Hat Enterprise
Linux 9.4 (64-bit)`), else the one the VM is configured with; the workbook has both. A VM that is off keeps the Tools
version vCenter last saw, and is not listed under *To look at*.

The email attaches an Excel workbook (`vm-vmware-tools-inventory_2026-11-03.xlsx`): **VMs** - a line per VM with its
vCenter, datacenter, folder, power, both guest OS names, Tools version, status (in words and as vCenter says it),
running or not, how it was installed, heartbeat, hardware version, what it is compatible with, firmware, ESXi host,
cluster and IP address; **Tools versions** and **Hardware versions** with their counts.

Amber when a VM is to look at; red only when a vCenter could not be read. The job output has a line per Tools version
(`VMware Tools 12.3.5: 140 VM(s) - current (120), guest managed (updated by the OS) (20)`), per hardware version, and
each VM to look at; the artifact `vm_tools` has the versions and the counts.

Set it up: a template *VM - VMware Tools inventory*, playbook `playbooks/vm_tools_report.yml`, the VMware vCenter
credential (read-only is enough), the execution environment of your other VMware jobs, no Limit, no survey;
`report_email_to` on its Variables, and a schedule (monthly, or after patching). On the report website it is on the
VMware tab.

| Setting | Default | |
|---|---|---|
| `vm_tools_templates` | `false` | `true` = templates counted and listed as VMs (else left out, their number in the subtitle) |
| `vm_tools_by_folder` | `true` | `false` = one table of every VM, with vCenter and folder columns |
| `vm_tools_max_rows` | `2000` | VMs listed in the email and on the page at most - the workbook always has every VM |
| `vm_tools_xlsx` | `true` | `false` = no workbook attached |

### VM performance history

*VM - collect performance* reads powered-on VMs and skips templates. If VMs in one vCenter share an
instance UUID, the job names them and skips them all.
The [right-sizing report](#the-vm-right-sizing-report) can read these samples with the same credential or a reader.
The **Operations > VI & NetApp** portal page reads this same history live (`docs/SITE_PORTAL.md#operations--vm-performance-history-on-vi--netapp-12070`).

1. Map `vmware` to **VMware vCenter** (read-only) and `report_db` to **Report database** (`report_writer`)
   in `aap_templates_credentials`. The all-in-one EE includes pyVmomi and PyMySQL.
2. Run **AAP - set up job templates**. On creation it schedules this VMware job at **04:00 and 16:00 Europe/Berlin**
   with concurrent runs off. Existing schedules stay as set. No Limit or survey is needed.
3. Launch **Check** to read without creating tables, writing points or pruning. Launch **Run** to start history.
   See [the table and grants](REPORT_DATABASE.md#vm-performance-history) if a database administrator creates tables.

Each run reads 24 hours of five-minute samples and fills missing slots without replacing saved values.
Where available, the job also reads seven days of 30-minute averages and 30 days of two-hour averages.
It retries each of those intervals while the powered-on VM has no rows for that interval.
After a longer interruption the older five-minute values
have already expired in vCenter. A rename keeps history. A new VM instance UUID starts new history.

The output and `vm_metrics` artifact count VMs read, those with gaps in the eight base counters or a late run,
and VMs without a unique instance UUID or readable five-minute values. Failed VM reads are counted by interval.
They show each vCenter's status, QueryPerf calls including retries, seconds, days stored, earliest dates for
summaries and points, coverage by interval and estimated table bytes. A vCenter without the 300-second interval is named and skipped.
Check its historical statistics settings. A few unreadable VMs get a note. If a vCenter fails or none of its
powered-on VMs returns five-minute data, the job saves available results and ends **FAILED**. Only vCenters
that supplied five-minute data are pruned. Database failures stop the job.

| Setting | Default | Meaning |
|---|---|---|
| `vm_metrics_batch` / `vm_metrics_workers` | 8 / 4 | VMs per query and parallel queries. VMs times counters never exceeds 64. A refused batch retries one VM at a time. |
| `vm_metrics_db_create` / `vm_metrics_db_timeout` | true / 10 | Create missing tables and wait up to this many seconds to connect. |
| `vm_metrics_point_days` / `vm_metrics_summary_days` | 100 / 400 | Clear older blobs and delete older rows respectively. Zero disables that action. |

### VM history from Aria Operations

**VM - import Aria history** optionally adds older five-minute CPU and memory samples to the
[report database](REPORT_DATABASE.md#aria-vm-history). Keep **VM - collect performance** running.
For each vCenter, VM and UTC day, the report uses the collector if it has five-minute points.
Otherwise it uses Aria points for that day or leaves a gap. Even one collector point keeps that
day's Aria points out. The report shows only the sources it used, for example
**History since 2026-10-01 - from vCenter collector / Aria Operations**. Its coverage, freshness
and live vCenter fallback rules still apply. Aria history has no ballooning, swap or ready counters,
so the report withholds CPU and memory cuts whenever it uses Aria for that VM.

#### Set up in four steps

1. Use `aap/credential_types/aria_operations.yml` for **Aria Operations**. Give a read-only inventory
   and statistics account, HTTPS host, password and authentication source. Keep certificate checks on.
   For a private CA, give the PEM file path inside the execution environment.
2. In **AAP - set up job templates**, map `aria_operations`, `vmware` and `report_db` under
   `aap_templates_credentials` to Aria Operations, VMware vCenter and the Report database writer.
   Run the setup job. It creates one template with concurrent runs off and a disabled daily schedule.
   If the schedule could not be added, the next setup run adds it. An existing schedule is left alone.
3. Launch **VM - import Aria history** with **Check only**. It needs no Report database credential and
   writes nothing. Compare its **sample** with vCenter (below). Ansible Check always forces Check only.
4. Launch **Import** for **2**, **7**, **30**, **60** or **90** days. After validation, enable the
   template's **06:00 Europe/Berlin** schedule (Import, 2 days).
   Run **VM - right-sizing report** with database access to see coverage.

#### What is imported and what is left out

- **Matching:** vCenter instance UUID and VM instance UUID only. A VM Aria knows only by MoRef or name
  is listed as `not imported: no instance UUID match`. Templates count when duplicates are checked: a
  UUID seen twice in vCenter or in Aria imports neither. A resource id that is not a UUID is skipped.
- **Keys** (fixed in the module, no discovery): `cpu|usagemhz_average` (MHz), `mem|active_average`
  and `mem|consumed_average` (KB), `cpu|usage_average` and `mem|usage_average` (percent), and the size
  that day from `cpu|corecount_provisioned` and `mem|guest_provisioned`. MHz and KB are stored as they
  are. A percentage is used for right-sizing only when the size that day is known (the same whole value
  all day). Otherwise the day is stored as "size unknown", and the report says how many days it left out.
- **Days:** whole UTC days before today, newest first, one request per day and 50 VMs. A day is stored
  in one transaction only when all its requests answered. A rerun asks only for the days still missing.
  A stored day is not asked again: a VM without data in Aria that day, or matched only later, keeps a
  gap for that day.
- **Samples:** a stamp counts for the five-minute slot it falls in. Two in one slot give their mean. A
  percentage is kept only in the slots where Aria also gave the size (vCPUs or memory). A key
  needs at least **144 of 288** slots (12 hours) that day, else it is left out. A VM-day with no key left,
  a value outside its range (CPU 0-150 %, memory 0-100 %, MHz 0-4,000,000) or an unexpected answer is
  skipped. A VM or key missing from an answer is "no data". Nothing stops the job for one VM.
- **Time limit:** about 28 minutes. The job stops cleanly before it, keeps the finished days and ends
  green with **n of m days imported - run again to continue**.

The job output counts all of it: `matched`, `not_imported` (by reason), `inventory_not_matched`,
`left_out` (VM-days by reason), `no_data` and `too_few` (per key), `size_unknown` and `result`.

#### The Check only sample

Check only reads the newest whole UTC day for up to three matched VMs in name order. The job hides
names and shows the VM instance UUID (`vm_uuid`) when valid. Each sample gives the size that day
and each value as Import would store it, for example
`mhz: 288 samples, 410 to 2400 MHz, mean 900`. Compare these with the VM's performance chart in vCenter
for the same day before the first Import. Active and consumed memory print in MB.

The suite-api paths, token headers, identifiers and stat keys are **unverified until the first Check only at a site**.

#### Aria troubleshooting

Open **AAP > Jobs > the failed job > Output** for the cause and the counts.
Check only can be repeated after correcting the cause.

| Code | What to check and how to fix it |
|---|---|
| SA-ARIA-01 | A required field is empty. Check the credential mappings and attach the credentials through setup. Import also needs the Report database. |
| SA-ARIA-02 | The address is unreachable or not a plain HTTPS host (no path, no port 0). Check the host, DNS and route from the execution environment. |
| SA-ARIA-03 | TLS failed. Check the certificate name, expiry and chain. Supply the trusted PEM CA in the execution environment. |
| SA-ARIA-04 | Login refused. Verify the account, password and authentication source before trying again. The job does not retry the login. |
| SA-ARIA-05 | The API refused a request or returned an unsupported response. On a redirect (for example to the vCenter login page) enter the Aria server's own name; the job does not show where it was sent. Check the HTTP status, read permissions and suite-api version. |
| SA-ARIA-06 | No VM matched by instance UUID. Check `not_imported` and compare the `vm_uuid` values in `not_imported_resources` with vCenter. |
| SA-ARIA-07 | The statistics answer has an unexpected shape. Check the suite-api version. |
| SA-ARIA-08 | Database operation failed. Check writer grants, schema version and the import lock. Wait for another import to finish. |
| SA-ARIA-09 | Time limit before the first day was stored, or a request timed out. Run again: finished days are kept. |
| SA-ARIA-10 | vCenter not read: login refused, no permission, TLS, or no vCenter address. Check the VMware vCenter credential. |

### The VM right-sizing report

*VM - right-sizing report* (`playbooks/vm_rightsizing_report.yml`) compares every powered-on VM's vCPUs and memory
with vCenter's statistics. It needs only the VMware vCenter credential. It never changes a VM or logs in to a guest.

The **Right-sizing** tab uses the [last full report](REPORT_DATABASE.md#vm-right-sizing-results).
A restricted run or a VM without an instance UUID leaves the tab unchanged. The job prints one line
and still produces the report. Direct Hide and Show entries require a VM reference. Prefix rules still use names.

**Memory is the less certain part. Never resize databases or Java on this report alone.** Active memory tells you
what the guest touched recently. Check the application's own settings and use inside the guest.

With an optional **Report database** credential (reader or writer), the report reads the last 60 days of
[stored samples](#vm-performance-history) in batches. It matches powered-on VMs by the vCenter and VM instance
UUIDs. History is read-only. Each VM needs seven full days of usable five-minute CPU
values (7 × 288 samples), including at least half the expected samples in the last three days (432 of 864).
For a shorter window, half of that window must be present. Gaps add no time. A VM with too few samples
or an ambiguous or missing UUID stays on vCenter history. The 30-minute and two-hour backfill never enters a
five-minute percentile. With enough CPU data but too few active memory readings, the report makes no memory change.

The fallback uses vCenter's 2-hour averages over 30 days, or 30-minute averages over 7 days where needed.
Both paths keep daily averages over the year and guest disks from VMware Tools.
[Full on purpose](DISK_SPACE.md#full-on-purpose) uses VM names and paths, plus Windows or SolarWinds labels
already available for that host and drive. A short name must be unique and cannot bridge different domains.
The report also reads 5-minute CPU averages over 24 hours and 30-minute averages over 7 days where available.
**Bursts under 5 minutes are not seen.** A missing interval is noted once per vCenter. Statistics level 1 is enough
for sizing. Swapped memory needs level 2. Samples from a different interval are skipped. A failed yearly read
blocks CPU and memory cuts for affected VMs. A failed short CPU read blocks CPU cuts on the vCenter fallback.

How it decides with the default settings:

- **CPU** targets 70% use at the 95th percentile (p95), with at least 2 vCPUs, even sizes from 4 up and at most
  half removed at once. With vCenter history the busiest available interval average must fit at 100%.
- **Stored CPU peaks** use the average of every three consecutive five-minute readings. A gap breaks the run.
  Even a peak below 85% can hold back a cut. The peak must fit at 100% CPU. A one-off keeps full weight for
  30 days, then drops to half and fades linearly to zero at 90 days. The report shows its age and weight.
- **Recurring peaks** keep full weight throughout the window. They occur in the same local hour on three separate
  days, on the same weekday and hour in three weeks, or on the first day of two months or the last day of two months.
  Elapsed time follows UTC slots across clock changes. The repeated local hour counts once per date.
  For growth, all three readings must reach 85%. Use the third-highest daily peak in the pattern, or the
  second-highest for the first or last day of the month. That repeated high level must fit at 85% CPU.
  Take the largest of the p95, sustained and recurring CPU needs before rounding and applying the limits.
  A nightly 20-minute run at 100% on 8 vCPUs calls for 10 vCPUs once it meets the growth rule.
- **Size changes** can make old percentages misleading. Where available, the report divides CPU MHz used
  (`cpu.usagemhz.average`) by today's vCPU count times the host's MHz per core. Without MHz, it multiplies
  the stored percentage by that day's vCPU count and divides by today's count.
  Stored CPU ready uses that UTC day's vCPU count. Active memory percentages use that day's memory in MB
  before comparison with today's size.
- **Limited** appears when the highest observed CPU use reaches 90% of a CPU limit. Even one stored five-minute
  reading counts at full weight. Check the limit before changing vCPUs.
  For example, 25% of 8 vCPUs at 2500 MHz reaches a 5000 MHz limit. All 8 stay. CPU and memory cuts respect reservations.
  Without host speed, the report checks the highest stored CPU MHz or vCenter's p95 MHz. Without either reading it keeps all vCPUs.
  A VM that also needs memory appears under *Too small* with the limit in its reasons.
- **The year's busiest day** can only hold back a cut. Turbo and I/O threads can take CPU over 100%. The report
  shows the reading and counts it as 100% for sizing. A memory day above 100% is suspect and left out. The reason
  counts days within 10 points of the busiest (`vm_rightsize_year_near_pts`).
- **Memory** starts at active memory plus 100%. At p95, 25% active or less with 85% consumed or more means
  *Check in the guest* and no memory cut. Ballooning or swapping at or above `vm_rightsize_taken_mb` also
  blocks memory cuts. Otherwise keep at least 90% of consumed p95. Keep at least 2 GB (Windows 4 GB),
  remove at most half and only suggest cuts of at least 25% and 2 GB.
- **Growth** needs 85% CPU or 90% active memory at p95, or a recurring high CPU peak, and that much use on
  at least 3 separate days (`vm_rightsize_grow_days`) in the selected window. A stored CPU day counts as busy
  if its own p95 reaches 85% or three consecutive readings reach 85%. A one-off peak cannot cause growth.
  Calendar days use `report_time_zone` when set, otherwise UTC.
  Fewer busy days go under *Watch*. Growth uses the memory minimum and the CPU reservation and busiest interval.
  Growth stops at twice the current size. The report says when the CPU need is higher.
- **Not enough history** means vCenter also has less than 90% of `vm_rightsize_min_days` (7 days by default).
- **CPU ready** of 5% or more means the VM spent time waiting for a physical CPU. Check the host before adding vCPUs.
- **Memory taken back** lists ballooning or swapping of 100 MB or more and limits below the VM's size. Check the host
  and the limit before resizing.
- **Confidence** of each suggestion: *High* with no doubt, *Medium* with one, *Low* with two or more. A doubt: fewer than
  21 days of history (`vm_rightsize_conf_days`); a suspect memory day left out; the year's busiest day holding the cut back;
  the 95th percentile within 10 points of the line it crossed - the 70% target for a cut, the 85% / 90% mark for growth
  when it was busy on fewer than half the days (`vm_rightsize_conf_margin_pts`); less memory for a VM of 32 GB or more with 10% or less active
  (`vm_rightsize_conf_mem_large_gb`, `vm_rightsize_conf_mem_low_pct`) - active memory understates what databases and
  Java hold, so check the application's own memory setting first. Start with the *High* ones.
- When CPU ready is low on every VM, the report says so first: fewer vCPUs then free capacity for other VMs - they do
  not make anything faster.

The email (and the page on the report website's VMware tab) has the counts on top - VMs checked, too big, too small,
about right, the vCPUs and memory the suggestions would free - then the tables: *Too small* (amber), *Limited* when present, *Memory taken
back by the host*, *Too big* (the suggested size in green; each the most certain first, then the most freed), *Watch:
busy on a few days*, *Guest disks nearly full*, *Not enough history*, *About right*, and *How the suggestions are
worked out*. Each size table has a *Confidence* column. The workbook it attaches,
`vm-right-sizing-report_2026-10-28.xlsx`, has every VM with every number (confidence and why, busy days, average,
95th percentile and busiest CPU averages by interval, host MHz, CPU limit, reservations, CPU ready, active and consumed
memory, the busiest day, ballooned and swapped memory, the fullest
disk) on one sheet and every guest disk on another, to sort and filter. The job's output lists each VM to change:
`app01: Too big (High) - vCPUs 8 → 4, memory 32 → 16 GB`; the job artifact `vm_rightsize` has the counts and the
changes, each with its confidence. When the database is readable, the subtitle counts VMs on five-minute
values. Open a VM row to see its source, sample days and any recurring peak in the report time zone.
The email includes these in *Why*. The workbook has one extra history column. Job output, ACT evidence
and the artifact include the same coverage and history for the suggestions they list. Both job output and the artifact include *Limited* VMs even when no size change is suggested.

Before you resize a VM: check its own peaks the statistics may not show (patching, backups, a yearly job older than a
year), and plan the change - removing vCPUs or memory needs the VM shut down, and adding them too unless CPU / memory
hot add is on (the report says so).

**ACT's review** (`vm_rightsize_act: true`, an ACT model key credential on the template, as for the capacity
planning): ACT reads the same numbers and the job's suggestion for each VM to change (too small first, then limited, then the most
freed, at most `vm_rightsize_act_max_items`) - with the job's own confidence and its doubts - and answers *Agree* or
*Adjust* with its own size, its reasoning and a confidence of its own; it often knows that a name or guest OS means a database or Java and keeps more memory. Its review comes
after the job's own tables, as a table with a line per VM, and then ACT's short summary (a line per batch it was asked
in). Names are masked before anything reaches the model.

Set it up: a template *VM - right-sizing report*, playbook `playbooks/vm_rightsizing_report.yml`, the VMware vCenter
credential, no Limit; `report_email_to` on its Variables; a schedule, monthly. Its settings, to change on the
template's Variables (`aap/extra_vars/vm_rightsizing_report.yml` has them all):

| Setting | Default | |
|---|---|---|
| `vm_rightsize_db` | `true` | Read stored values with an optional Report database credential. Set false for vCenter alone. |
| `vm_rightsize_db_days` | `60` | Rolling days to read, capped at `vm_metrics_point_days` when retention is positive. |
| `vm_rightsize_days` | `30` | fallback days of history (at most 30: what vCenter keeps of 2-hour averages) |
| `vm_rightsize_year` | `true` | also each VM's busiest days of the last year (they only hold a cut back) |
| `vm_rightsize_year_near_pts` | `10` | days of the year within this many points of the busiest are counted in the reason |
| `vm_rightsize_min_days` | `7` | Full days of samples required for stored history. The vCenter fallback needs 90% of this span. |
| `vm_rightsize_clusters` / `vm_rightsize_vms` / `vm_rightsize_exclude` | `[]` | only the VMs of these clusters / only these VMs / never these VMs (names, `*` and `?`) |
| `vm_rightsize_cpu_target_pct` | `70` | vCPUs suggested for about this % busy (95th percentile) |
| `vm_rightsize_cpu_high_pct` | `85` | CPU at this % or more (and on `vm_rightsize_grow_days` days) = too small |
| `vm_rightsize_grow_days` | `3` | more vCPUs or memory only when busy on this many separate days or more in the selected window |
| `vm_rightsize_cpu_max_cut_pct` | `50` | never more than this % fewer vCPUs at once |
| `vm_rightsize_min_vcpus` / `vm_rightsize_min_vcpus_windows` | `2` / `2` | never fewer vCPUs |
| `vm_rightsize_ready_warn_pct` | `5` | CPU ready at this % or more is said |
| `vm_rightsize_mem_headroom_pct` | `100` | memory suggested = active memory plus this % |
| `vm_rightsize_mem_high_pct` | `90` | active memory at this % or more (and on `vm_rightsize_grow_days` days) = too small |
| `vm_rightsize_mem_max_cut_pct` | `50` | never more than this % less memory at once |
| `vm_rightsize_mem_held_pct` | `70` | no memory cut when the guest holds (consumed) this % or more: *Check in the guest* |
| `vm_rightsize_app_mem_vms` | `[]` | SQL, Java and other servers that keep the memory they are given: no memory suggestion (names, `*` and `?`). Servers with a database disk are found by themselves. |
| `vm_rightsize_min_change_pct` | `25` | a smaller memory size only when this % (and 2 GB) smaller or more |
| `vm_rightsize_min_mem_gb` / `vm_rightsize_min_mem_gb_windows` | `2` / `4` | never less memory (GB) |
| `vm_rightsize_taken_mb` | `100` | ballooning or swapping from this many MB is reported and blocks memory cuts |
| `vm_rightsize_conf_days` / `vm_rightsize_conf_margin_pts` | `21` / `10` | confidence: fewer days of history, or the 95th percentile within this many points of its line, is a doubt |
| `vm_rightsize_conf_mem_large_gb` / `vm_rightsize_conf_mem_low_pct` | `32` / `10` | confidence: less memory for a VM this large with this little active is a doubt |
| `vm_rightsize_disk_warn_pct` | `90` | guest disks this % used or more are listed |
| `vm_rightsize_max_rows` | `500` | rows per table in the email (the workbook has every VM) |
| `vm_rightsize_xlsx` | `true` | `false` = no workbook attached |
| `vm_rightsize_batch` / `vm_rightsize_workers` | `10` / `4` | VMs per statistics query (never more than 64 VMs x counters), and queries at a time (lower the batch if vCenter refuses: `vpxd.stats.maxQueryMetrics`) |
| `vm_rightsize_act` | `false` | ACT reviews the suggestions (`vm_rightsize_act_max_items` 40, `vm_rightsize_act_batch`, `vm_rightsize_act_model_timeout`) |

The job is green unless a vCenter could not be read, or ACT was asked and did not answer (the report is still
emailed). The vCenter account needs no more than read-only: the statistics come with it.

### The VMware version report

*VMware - version report* (`playbooks/vmware_version_report.yml`) lists the version and build of each vCenter
(`vmware_vcenters`; `vmware_datacenter` for one datacenter's hosts) and of every ESXi host it manages - no survey,
read-only, the version and build exactly as vCenter reports them. At the top, the counts: vCenters, ESXi hosts, ESXi
versions, ESXi builds, clusters on more than one build. Then:

- **vCenters** - each with its version, build and product name, its number of hosts and their versions
  (`8.0.3 (12), 8.0.2 (4)`);
- **ESXi builds in use** - each version and build, the newest first, with how many hosts run it, in which vCenters and
  clusters;
- **a table per vCenter** - every host by datacenter and cluster, with its version, build and state (not responding,
  maintenance mode). A cluster whose hosts run more than one build is named above its table (an update in progress, or
  a host left behind). A host that is not connected may have no version to report: `-`.

Amber only when an ESXi host is at a newer version than the vCenter that manages it - vCenter must be at its hosts'
version or newer, so update vCenter first (listed on top, *ESXi newer than its vCenter*); red only when a vCenter could
not be read. Update names (*Update 3*, *P05*) and support dates are not in the report: they are not something vCenter
says, and a table of them in this job would go out of date - look a build up in VMware's release notes. The email
attaches every vCenter and host as an Excel workbook (`vmware-version-report_2026-10-28.xlsx`: a sheet of vCenters, a
sheet of ESXi hosts); the job output has a line per vCenter (`vc01.example.mil: vCenter 8.0.3 build 24322831; ESXi
8.0.3 build 24022510 (12)`); the artifact `vm_versions` has the vCenters, the builds in use and the counts.

**ESXi patch age** (1.61.0): the days since each host's last update, by cluster. The same tables as the health
reports' patch age ([RUNBOOKS.md](RUNBOOKS.md#patching)), and squares per host on the website. Late: more than
`patch_age_esxi_late_days` (35) days; due soon (Low) 7 days before (`patch_age_due_days`).

vCenter has no read-only "last update" date. The report works it out from its own earlier runs (the `vm_versions`
artifact, read from AAP with the strip of past runs' credential) and each host's boot time:

| What the history shows | Last update |
|---|---|
| the host's build changed between two runs | the boot time the new build came with (else the first run that saw it): a real date |
| the build did not change | at least since the oldest run with this build, or the host's earliest boot with it (an update needs a restart) |

"At least N days" is **late** when N is over the limit. Under the limit it is **Not known yet** (Low), never on time:
the date is known once the build changes, or after 35 days of history. A reboot without a new build changes nothing.
`patch_age_esxi: false` leaves the section out. The workbook has *Patch age by group* with its Trend line (1.62.0) and
*Patch age*, every host.

Set it up: a template *VMware - version report*, playbook `playbooks/vmware_version_report.yml`, the VMware vCenter
credential (read-only is enough), the execution environment of your other VMware jobs, no Limit, no survey;
`report_email_to` on its Variables, and a schedule (monthly, or after patching). On the report website it is on the
VMware tab.

### The VMware hardware inventory

*VMware - hardware inventory* (`playbooks/vmware_hardware_report.yml`) lists the hardware and software of every ESXi
host of each vCenter (`vmware_vcenters`; `vmware_datacenter` for one datacenter's hosts) - no survey, read-only, all
from vCenter's API: nothing is run on a host, and the read-only vCenter account is enough. At the top, the counts: ESXi
hosts, models, BIOS versions, ESXi builds, hosts with a serial number. Then:

- **Models** - each server model (vendor and model), how many hosts, the BIOS versions they run and how many hosts run
  each (`1.10.2 (12), 1.9.0 (2)`: two hosts left behind by a BIOS update), and their ESXi builds;
- **ESXi hosts** - every host: vCenter, cluster, vendor, model, **serial number** (the service tag), BIOS version and
  date, CPUs (sockets, model, cores), memory, ESXi version and build, its NICs (`2x bnxtnet 25G`) and storage adapters
  (`lpfc (Fibre Channel)`), and its state;
- **Not all read** - what could not be read for a host (its VIBs or image profile), with the rest of the host in.

The email attaches all of it as an Excel workbook (`vmware-hardware-inventory_2026-11-02.xlsx`), a row each:

| Sheet | What |
|---|---|
| ESXi hosts | everything above, plus the asset tag, CPU threads and the image profile (the vendor's ESXi image, e.g. `(Updated) DEL-ESXi-...`) |
| NICs | each physical NIC: driver, speed (`down` when it has no link), MAC, PCI slot |
| Storage adapters | each adapter: kind (Fibre Channel, iSCSI, local / RAID, SAS, NVMe), model, driver, status |
| Software components | what vCenter's *Hardware Status > Software components* shows for the host: the drivers and the firmware the server's vendor reports (CIM), each with its version |
| VIBs | every installed VIB: name, version, vendor, install date (`vm_hardware_vibs: false` to leave them out) |

**Firmware:** vCenter has no field for a NIC's or adapter's firmware. The BIOS version is in the report, and the other
firmware versions are in *Software components* only as far as the server vendor's CIM provider reports them there
(Dell, HPE and Lenovo images usually do; a plain VMware image shows the drivers only).

Amber when a host is not connected (what vCenter last knew of it; its software not read); red only when a vCenter could
not be read. The job output has a line per model (`Dell Inc. PowerEdge R750: 14 host(s); BIOS 1.10.2 (12), 1.9.0 (2);
ESXi 8.0.3 build 24022510 (14)`); the artifact `vm_hardware` has the models and the counts.

Set it up: a template *VMware - hardware inventory*, playbook `playbooks/vmware_hardware_report.yml`, the VMware vCenter
credential (read-only is enough), the execution environment of your other VMware jobs, no Limit, no survey;
`report_email_to` on its Variables. Run it when you need the inventory, or on a schedule (monthly). On the report
website it is on the VMware tab.

| Setting | Default | |
|---|---|---|
| `vm_hardware_vibs` | `true` | `false` = the VIBs not read (one call per host) |
| `vm_hardware_max_rows` | `2000` | ESXi hosts listed in the email and on the page at most - the workbook always has every host |
| `vm_hardware_xlsx` | `true` | `false` = no workbook attached |

## Snapshots: the report, the cleanup, and the approval workflow

### The idea, in one picture

```
 1. SNAPSHOT REPORT          looks at every VM and makes a list of its snapshots.
         |                   It changes nothing. It emails you the list.
         v
 2. APPROVAL                 AAP stops and waits. A person reads the list and
         |                   clicks Approve (go ahead) or Deny (stop).
         v  (only on Approve)
 3. SNAPSHOT CLEANUP         deletes the old snapshots that were ON THAT LIST -
                             nothing else - and emails what it deleted.
```

Think of it like cleaning out a fridge: first someone writes down everything old in it (the
report), then a grown-up says "yes, throw those out" (the approval), then the helper throws out
**only what is on the paper** (the cleanup). Anything someone put a "keep" label on stays.

### What the report shows

For every snapshot of every VM: the VM, the snapshot's name, when it was taken, **who took it**,
how many days old it is, how big it is (MB, GB or TB), the VM's folder and the description.
Oldest first. **Every snapshot is in that list, whatever its age** - even one taken an hour ago.
Then two short lists on top:

- **To delete:** snapshots older than 5 days (`vm_snapshot_max_age_days`).
- **Held back:** old snapshots the cleanup will never delete, each with the reason.

The email's heading and subject always say the limit, e.g. `VMware snapshot report (older than 2
days): 4 to delete (310 GB); 23 snapshot(s) on 17 VM(s)`.

**To use another number of days than 5:**

| Where | Change |
|---|---|
| In the workflow | the survey answer when you launch it - or for good: the workflow > **Survey** tab > the question > **Default** `2`. The report and the cleanup both use it: after the approval, snapshots older than 2 days are deleted. |
| The report template on its own | Templates > `VM - snapshot report` > Edit > **Variables**: `vm_snapshot_max_age_days: 2` |

In the workflow, the survey answer wins over the template's Variables.

"Who took it" comes from vCenter's history. vCenter forgets old history (often after 30 days), so
for an old snapshot it may say **unknown**. Snapshots taken by the "VM - snapshot" job also have the
AAP user in their description.

### What the cleanup never deletes

| Never deleted | Why | Change it with (in `playbooks/group_vars/all.yml`) |
|---|---|---|
| A snapshot whose name or description says **keep** or **do not delete** | someone wants it kept | `vm_snapshot_keep_regex` |
| Any snapshot of the VMs on your do-not-touch list | domain controllers, vCenter, ... | `vm_snapshot_cleanup_exclude_vms: [DC*, VCSA*]` (`*` = anything) |
| Any snapshot of a VM in a datacenter on your list | a datacenter (DR site, a lab) whose snapshots someone else looks after | `vm_snapshot_cleanup_exclude_datacenters: [DRSITE]` (the datacenter's name in vCenter) |
| Any snapshot of a VM running in a cluster on your list | a cluster (SQL, management) whose snapshots are done by hand | `vm_snapshot_cleanup_exclude_clusters: [SQL*, MGMT*]` (a VM on a host in no cluster is not matched) |
| Any snapshot of the VMs in `vmware_protected_vms` and of the hosts in `vmware_protected_groups` | the same protected VMs as for restart | `vmware_protected_vms`, `vmware_protected_groups` |
| Any snapshot of the AAP server | AAP must never be put at risk by AAP | (always) |
| With words in `vm_snapshot_cleanup_name_words`: a snapshot whose **name** contains none of them | only the patching snapshots are cleaned up (any case; `Patch` also matches `Patching`, `Patches` - and `dispatch`). Empty (the default) = any name | `vm_snapshot_cleanup_name_words: [Patching, Patches, Patch]` |
| A snapshot bigger than **1 TB**, or whose size is unknown | merging a huge snapshot can take hours and slow the VM: do it by hand, at a quiet time | `vm_snapshot_cleanup_max_size_gb: 1024` |
| More than 50 snapshots in one run | a typo in the days would otherwise delete everything | `vm_snapshot_cleanup_max: 50` |
| Anything that was not on the approved list | the approver only said yes to that list | (always, in the workflow) |

### Set it up (once)

**Step 0 - what you need first** (see "Before you start" above): the VMware vCenter credential, the
execution environment with `vmware.vmware`, and the mail relay in `all.yml` ("Email the report").

**Step 1 - your do-not-touch list.** In VS Code, in `playbooks/group_vars/all.yml`, add (with your
VM names; `*` matches anything) - then Commit, Sync Changes, and sync the project in AAP:

```yaml
vm_snapshot_cleanup_exclude_vms: [DC*, VCSA*, AAP*]
```

**Step 2 - the report template.** Templates > Create template > Create job template:
- Name: `VM - snapshot report`
- Inventory: your inventory with the `aap` group
- Project: site-automation. Playbook: `playbooks/vm_snapshot_report.yml`
- Execution environment: the one with `vmware.vmware`
- Credentials: your **VMware vCenter** credential
- Leave Limit empty. No survey. Save.

**Step 3 - the cleanup template.** The same again:
- Name: `VM - snapshot cleanup`
- Playbook: `playbooks/vm_snapshot_cleanup.yml`
- Tick **Prompt on launch** next to **Job type** (this lets you do a dry run - below).
- No survey. Save.

**AAP - set up job templates makes this workflow (1.107.0)**, with its survey (the team's address left empty: type it as the
question's default). Steps 4.1 to 4.4 are the manual way.

**Step 4 - the workflow.** Templates > Create template > **Create workflow job template**:
- Name: `VM snapshot cleanup (with approval)`, your organization. Save.
- **Survey** tab > Create survey question - two questions, then switch the survey **on**:

  | Question | Answer variable name | Answer type | Default |
  |---|---|---|---|
  | Delete snapshots older than how many days? | `vm_snapshot_max_age_days` | Integer, required, minimum 1 | `5` |
  | Email the reports to | `report_email_to` | Text | your team's address |

  The workflow hands these answers to both jobs, so the report and the cleanup use the same days.

- **Visualizer** (the boxes):
  1. Click **Add step**. Node type: **Job template**. Pick `VM - snapshot report`. Save.
  2. Hover over that box > **Add step and link** (the plus sign). Node type: **Approval**. Name:
     `Delete the snapshots listed in the report?`. Timeout: e.g. `1 day` (no answer by then = no).
     Run type: **Run on success**. Save.
  3. Hover over the approval box > **Add step and link**. Node type: **Job template**. Pick
     `VM - snapshot cleanup`. Run type: **Run on success** (after an approval, that means: approved). Save.
     **Never Run always here:** the cleanup would then also run when the approval is denied or times
     out - and it still gets the report's list, so it would delete. (Check the link's label in the
     Visualizer: green *Run on success*, not blue *Run always*.)
  4. Click **Save** at the top of the Visualizer.

**Step 5 - who may approve.** On the workflow: **User Access** (or Team Access) > Add > pick the
people > role **Approve**. They need no other rights. Optional: **Notifications** tab > turn on
the approval notification so they get an email when something waits for them.

**Step 6 - when it runs.** On the workflow: **Schedules** > Create schedule (e.g. every Monday 7:00).
Or launch it by hand.

### Run it

1. Launch the workflow (or the schedule does). Answer the survey (or keep 5 days).
2. The report runs and **emails the list**: what will be deleted, what is held back (Low: never deleted automatically), and why.
3. AAP waits at the approval. Open **Automation Execution > Administration > Workflow Approvals**
   (or the workflow job's view) > the approval > **Approve** or **Deny**.
4. On **Approve**: the cleanup deletes the snapshots from that list that are still there, and still
   that old, and **emails what it deleted** (and how much space came back). On **Deny** or timeout:
   nothing is deleted.

The cleanup's email can be sent only when something was actually deleted:
`vm_snapshot_cleanup_email_only_if_deleted: true` (in the cleanup template's Variables).

### Dry run: try it, delete nothing

- **The safest first try: say no.** Launch the workflow, read the report email, then **Deny** the
  approval. The report only reads, so nothing changed anywhere.
- **See exactly what the cleanup would delete, without deleting:** in the workflow's Visualizer,
  click the `VM - snapshot cleanup` box > **Edit** (pencil) > Job type **Check** > Save, and save
  the Visualizer. Run the workflow and **Approve**: the cleanup job's output lists
  `WOULD DELETE ...` for each snapshot and deletes nothing (and sends no email). Set the box back to
  **Run** afterwards. (This needs the Step 3 tick "Prompt on launch" for Job type.)
- **Without the workflow:** launch `VM - snapshot cleanup` on its own. With no approved list and no
  `vm_snapshot_cleanup_confirm: true` it only lists what it would delete - it never deletes.

### Without the workflow

To clean up by hand, make a separate template (not the one in the workflow) on
`playbooks/vm_snapshot_cleanup.yml` with a survey: `vm_snapshot_max_age_days` (Integer, 5) and
`vm_snapshot_cleanup_confirm` ("Delete them?", Multiple choice `false` / `true`, default `false`).
With `false` it only lists; with `true` it deletes - with every rule above still in place.

#### Only the patching snapshots, without the approval

Until the workflow's approval works, the cleanup can run on its own, on a schedule, and delete
**only** the snapshots whose name contains `Patching`, `Patches` or `Patch` - every other snapshot
is left alone and listed as held back, with the reason `its name has none of: Patching, Patches, Patch`.

1. In `playbooks/group_vars/all.yml` (so the snapshot report lists the same ones as "To delete"):

   ```yaml
   vm_snapshot_cleanup_name_words: [Patching, Patches, Patch]
   ```

   Any case matches, anywhere in the name: `Pre-Patching 10/14`, `PATCHES oct`, `patch-web01`. The
   name only, not the description. `Patch` alone already matches the other two; keep all three if you
   like the list to say what you mean. A phrase works too: `[Patch Tuesday]`. The snapshots *Patch
   hosts* takes right before patching (`patch_snapshot`, [RUNBOOKS.md](RUNBOOKS.md#snapshot-before-patching))
   are named `patching`: these words match them.
2. Make a separate template (not the one in the workflow): `VM - snapshot cleanup (patching)`,
   playbook `playbooks/vm_snapshot_cleanup.yml`, credential `VMware vCenter`, **Variables**:

   ```yaml
   vm_snapshot_cleanup_confirm: true
   ```

3. **First, a dry run:** launch it with Job type **Check** (tick "Prompt on launch" for Job type).
   The output and email list `WOULD DELETE ...` for each patching snapshot and `HELD BACK ...` for
   the others - nothing is deleted. Check the list; then launch it for real, and schedule it (e.g.
   daily, after the patching window).

Still in force: the age (`vm_snapshot_max_age_days`, 5 - a patching snapshot taken yesterday waits;
`0` = any age), the keep words, the do-not-touch VMs, the AAP server, the 1 TB limit and at most 50
in one run. The email's subject says it: `VMware snapshot cleanup: deleted 4 snapshot(s) older than
5 days whose name has Patching, Patches or Patch (120 GB)`. When the workflow works, the setting can
stay: the report then lists only the patching snapshots for approval - or set it back to `[]`.

## Pick lists: choose what to restart, which snapshots to delete

The other jobs ask for VM names typed in. Here whoever launches the job **picks from a list** in the
survey - the snapshots that may be deleted right now, or the VMs that may be restarted (or only the
ones that look hung) - and ticks the ones to do.

### Why the list needs a job of its own

AAP cannot fill a survey from vCenter when you click Launch: a survey's choices are fixed text,
saved with the template. And inside a workflow nothing can ask a question halfway: an **approval
step takes no input** (only Approve or Deny), and the surveys of the job templates inside a
workflow are **never asked** - only the workflow's own survey, at launch. So the picking happens at
launch, from a multiple-choice question whose choices a scheduled job keeps current:

```
 VM - refresh the pick lists     every 30 minutes: reads vCenter, writes what may be done NOW as the
         (schedule)              choices of the question in the survey of the templates you name
         .
         .   later, a person launches:
         v
 workflow survey                 ticks the snapshots (or VMs) in the list
         |
 1. PLAN  (the pick job)         finds each pick again in vCenter, live, and lists exactly what will be
         |                       done - the ones that are gone or no longer allowed are skipped, with
         |                       the reason. Changes nothing.
 2. APPROVAL                     a person reads the plan and clicks Approve or Deny
         |  (only on Approve)
 3. DO IT (the same pick job)    does exactly the plan - checked live once more - nothing else
```

Each choice is readable text that ends with the item's IDs in brackets, e.g.

```
DC0_C0_RP0_VM1: "Pre-Patching-Oct" (12.4 GB, 6.2 days old, taken 2026-10-14 08:12 UTC) [vc01.yoursite.mil/vm-42/7]
web01 (no heartbeat, up 3.2 days, DC1 / PROD-CL01, guest web01.yoursite.mil 192.0.2.20) [vc01.yoursite.mil/vm-42]
```

The brackets are the vCenter, the VM's ID and (for a snapshot) the snapshot's ID: two snapshots
with the same name, or two VMs with the same name in different vCenters, are never mixed up.

### What may be picked

| List | Offered | Never offered (counted in the refresh's output, with the reason) |
|---|---|---|
| Snapshots | every snapshot at least `vm_pick_snapshot_min_age_days` old (0 = any age): the ones the **snapshot cleanup could delete**, and (`vm_pick_snapshot_offer_held: true`, the default, 1.118.3) the ones it **holds back** - a name or description that says keep, the excluded VMs (`vm_snapshot_cleanup_exclude_vms`), datacenters and clusters, the hosts of `vmware_protected_groups` (a database server, say), the VMs of `vmware_protected_vms` that `vm_pick_snapshot_offer_vms` lists, bigger than `vm_snapshot_cleanup_max_size_gb` (1 TB) or size unknown - each choice ending with why it is held (below). The name words are never used: they only narrow the automatic cleanup | **the AAP server's own snapshots** (the inventory's `aap` / `aap_hosts` hosts, by VM name, guest host name or IP address), the VMs of `vmware_protected_vms` - where the AAP VM is named (step 4 above) - unless `vm_pick_snapshot_offer_vms` lists them (never the AAP VM; only with an `aap` group), the hosts `site_exclude_hosts` / `site_exclude_groups` leave out of every job, VM templates, bigger than `vm_pick_snapshot_max_size_gb` (0 = no limit). `vm_pick_snapshot_offer_held: false`: every hold too, as before 1.118.3 |
| VMs | every VM that is **powered on**, among `vm_pick_reboot_vms` / `vm_pick_reboot_clusters` / `vm_pick_reboot_folders` (empty = all) | templates, VMs that are off, the AAP server and the protected VMs (the same rules as every restart), `vm_pick_reboot_exclude_vms` |
| Hung VMs (`vm_pick_reboot_only_hung: true`) | powered on, VMware Tools **installed**, but **no heartbeat** (red in vCenter) or Tools **not running** - and up for `vm_pick_hung_min_minutes` (15) at least | a VM that is still starting (it has neither yet), a VM without VMware Tools (vCenter cannot tell if it is hung) |

**Held snapshots (1.118.3).** The holds are for the automatic cleanup; a person picking chooses. A held
snapshot's choice says why, between its details and its IDs:

```
DB01: "nightly" (420.0 GB, 9.1 days old, taken 2026-11-14 01:00 UTC) [held: protected VM] [vc01.yoursite.mil/vm-7/3]
SQL02: "pre-upgrade" (1.30 TB, 6.0 days old, taken 2026-11-17 22:00 UTC) [held: 1.30 TB - consolidation can take long and stun the VM] [vc01.yoursite.mil/vm-9/2]
```

The holds read `protected VM`, `excluded VM`, `excluded datacenter`, `excluded cluster`, `name says keep`,
`size unknown`, or the size. A held snapshot picked is deleted (after the workflow's approval, as any pick); the
plan says `WOULD DELETE ... - it is held: <reason>`, the job `DELETED ... - deleted - it was held: <reason>`. A big
one gets one warning first: vCenter merges it into the disks, which can take hours and stun the VM - pick a quiet
time. The pick job checks the hold again: a snapshot that is held now but whose choice did not say so (the list
was older than the hold), or says another kind of hold, is skipped - refresh the list and pick it again. The AAP
server's own snapshot is refused, also when its ID is typed in. `vm_pick_snapshot_max_size_gb` (0 = no limit)
caps what may be picked: bigger, or of unknown size, is neither offered nor deleted.

A list has at most `vm_pick_max_choices` (200) choices; the refresh's output says how many more
there were. With nothing to pick, the list has one line `(nothing to pick: ... - list of <time>)`,
which the pick jobs ignore. The question's description ends with when the list was made, e.g.
`[pick list of 2026-10-20 10:00 UTC: 12 snapshot(s) that may be deleted]`.

### Set it up (once)

**Step 1 - the pick job templates.** Templates > Create template > Create job template, twice:

| Name | Playbook | Credentials | Job type |
|---|---|---|---|
| `VM - delete picked snapshots` | `playbooks/vm_snapshot_delete_picked.yml` | VMware vCenter | tick Prompt on launch (dry runs) |
| `VM - restart picked VMs` | `playbooks/vm_reboot_picked.yml` | VMware vCenter | tick Prompt on launch (dry runs) |

Inventory: your inventory with the `aap` group. Execution environment: the one with
`vmware.vmware`. Leave Limit empty. **Do not tick Prompt on launch for Variables** (the step after
the approval must get its plan from the step before, not from whoever launches). No survey.

**AAP - set up job templates makes both workflows (1.107.0)**, each with its survey and the placeholder choice. The
refresh then writes the choices; the job never changes a survey that is there. A survey that is there
without the pick list's question (another job made it first, e.g. only the email question) gets the question from
the refresh itself (1.118.3), after its own questions, which stay as they are; as Check it says it would add it. The steps below are the manual way.

**Step 2 - the workflows**, one per list. Templates > Create template > Create workflow job template:

- `VM - delete picked snapshots (workflow)`. **Survey** tab > Create survey question:

  | Question | Answer variable name | Answer type | Required | Choices |
  |---|---|---|---|---|
  | Snapshots to delete | `vm_snapshot_picks` | **Multiple choice (multiple select)** | yes | type one placeholder, e.g. `(nothing to pick yet)` - the refresh replaces it |

- `VM - restart picked VMs (workflow)`. **Survey**:

  | Question | Answer variable name | Answer type | Required | Choices / default |
  |---|---|---|---|---|
  | VMs to restart | `vm_reboot_picks` | **Multiple choice (multiple select)** | yes | a placeholder, as above |
  | How | `vm_power_mode` | Multiple choice | yes | `guest`, `hard`; default `guest` (`hard` for the hung list) |

  Switch each survey **on**.

- **Visualizer** of each: (1) **Add step**: Job template `VM - delete picked snapshots` (or
  `restart picked VMs`). (2) On it, **Add step and link**: **Approval**, e.g. `Do exactly this
  plan?`, timeout e.g. 4 hours, Run type **Run on success**. (3) On the approval, **Add step and
  link**: the **same** job template again, Run type **Run on success** - never Run always. Save.

  The first run of the job plans (inside a workflow it never deletes or restarts before an
  approval, whatever its Variables say); its plan goes to the approval and on to the second run
  (job artifact `vm_snapshot_pick_plan` / `vm_reboot_pick_plan`), which does exactly that. When
  nothing that was picked can be done any more, the plan step fails and the workflow stops there.

**Step 3 - who may launch and approve.** On each workflow: User Access > the service desk > role
**Execute** (launch) and the approvers > role **Approve**.

**Step 4 - the refresh.** One more job template:

- Name: `VM - refresh the pick lists`. Playbook: `playbooks/vm_pick_refresh.yml`.
- Credentials: **VMware vCenter** and **Red Hat Ansible Automation Platform** (its AAP user needs
  the **Admin** role on the two workflows - to write their surveys).
- **Variables** (`aap/extra_vars/vm_pick_refresh.yml` has every setting):

  ```yaml
  vm_pick_snapshot_templates: ["VM - delete picked snapshots (workflow)"]
  vm_pick_reboot_templates: ["VM - restart picked VMs (workflow)"]
  # vm_pick_reboot_only_hung: true        # the restart list: only the hung VMs
  # vm_pick_reboot_clusters: [PROD-*]     # ... of these clusters
  ```

  A job template and a workflow with the same name: `{template: "<name or ID>", kind: workflow}`.
- **Schedules** > every 30 minutes (or what suits you). Run it once by hand first: its output lists
  every choice it wrote, and what it held back and why.

To have both a list of every VM and a list of only the hung ones, make two refresh templates (one
with `vm_pick_reboot_only_hung: true`) writing into two workflows.

### Run it

1. Launch the workflow. The survey shows the list as it was at the last refresh (its time is in the
   question's description). Tick what to do; pick **How** for a restart.
2. The plan step lists `WOULD DELETE ...` / `WOULD RESTART ...` for each pick that can still be done,
   and `SKIPPED ... - <reason>` for the others: deleted or renamed since the list was made, held back
   now, powered off, no longer hung, a guest restart of a VM without VMware Tools running.
3. The approver reads that plan (the plan step's output) and approves or denies.
4. On **Approve**: the same checks again, then exactly the plan - `DELETED ...` / `RESTARTED ...`.

Never more than `vm_pick_max` (20) in one run: more picks are refused, nothing done. As **Check**
(a dry run), no step changes anything.

**Without a workflow:** launch `VM - delete picked snapshots` or `VM - restart picked VMs` on its
own with a survey of its own (the same question, and name that template in the refresh's settings).
It only lists the plan, unless `vm_pick_confirm: true` (a survey question "Do it now?", `false` /
`true`) - then it does the picks at once, with every check above. Inside a workflow
`vm_pick_confirm` is never used.

### Limits

- **The list is as fresh as the last refresh.** Every pick is checked again, live, before anything
  is done - a pick that is gone or no longer allowed is skipped, never guessed - but something new
  since the refresh is not in the list until the next one.
- **The approval is all or nothing.** The approver approves the whole plan or none of it. To leave
  one out: Deny, launch again and pick fewer.
- AAP checks a survey answer against the choices: if the refresh replaced the list while someone had
  the survey open, AAP may refuse their launch - open the survey again.
- The heartbeat comes from VMware Tools. A VM without VMware Tools is never in the hung list.
- Tested against vcsim and a fake AAP (`tests/vmware/run_vmware_test.sh`, `tests/test_aap_survey.py`),
  not a real AAP survey: run the refresh once by hand and look at the workflow's survey before you
  schedule it.

## Health: every datacenter, cluster and host

The read-only **VM - health report** answers "is the virtual infrastructure healthy?" for every
vCenter (the credential's and `vmware_vcenters`), every datacenter, every cluster and every host - in
one email, coloured by severity, with what to do for each problem. The alarms themselves, failed
logins and the day's events are in the **alarms report** below: run both every morning (workflow 18
in [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md)).

### What the report shows

| Section | What is in it |
|---|---|
| Every host, by cluster (1.65.0) | on the website: the heat grid, below |
| Hosts that are not OK (1.65.0) | on the website: each host not OK, worst first, and how long it has been so |
| Clusters: CPU and memory over 30 days (1.65.0) | each cluster's CPU and memory used, the first day and now. The email has it too |
| Needs attention | every problem found, most severe first: severity, the object (vCenter, datacenter, cluster or host), the problem, **what to do**, and where it is (datacenter / cluster) |
| Datacenters | each datacenter with everything in it: clusters, hosts, hosts running VMs, in maintenance, not connected, its problems |
| Clusters | each cluster: hosts running VMs, **vSphere HA** (on or OFF, what admission control reserves, host agents not OK), **DRS** (on or OFF, automation level, score, recommendations waiting), **vCLS** (normal or RETREAT MODE), CPU and memory used, alarms, problems |
| Hosts | every host, by datacenter and cluster (standalone hosts too): connection, maintenance mode, the **HA agent** (primary, secondary, isolated, partitioned ...), **hardware** (sensors and hardware status not green), CPU and memory used, days up, the **clock** against vCenter's, ESXi version and build, alarms |
| Temperature | each host’s worst temperature sensor, grouped by cluster |
| vCenter | each vCenter's version and the alarms on vCenter itself |
| Single sign-on and OCSP | below |
| Network drops and errors | each ESXi host and powered-on VM that dropped packets or had network errors, by NIC - below |
| How it was read | how long each stage of the read took, and any host that gave no answer in time ("Read speed", below) |

On the website, **Temperature** shows one dot per host, coloured by the worst sensor state
ESXi reports. Standalone hosts appear under **No cluster**. Select **Show** for healthy hosts
or clusters, then open a host to see every sensor, its state and its reading in Celsius.
ESXi supplies no temperature limits.

On top: the counts in coloured boxes (hosts not connected, HA problems, DRS problems, hosts with
hardware faults, triggered alarms). **Hottest sensor** identifies the host, sensor and reading.
At each severity, temperature faults appear first in **Needs attention**, with their readings.
The subject says it in one line, e.g.
`[AAP] VMware health report: 2 critical, 3 warning(s) - 3 datacenter(s), 7 cluster(s), 26 host(s)`.

| Colour | What |
|---|---|
| **Red (critical)** | a host not connected to vCenter (or powered off); a host's HA agent isolated, partitioned, unreachable or in error; vCLS retreat mode on a cluster with DRS (DRS stops); a red hardware sensor; a red alarm; CPU or memory from 95 %; a host's clock 5 minutes or more off vCenter's |
| **Amber (warning)** | HA or DRS off on a cluster of 2 or more hosts; HA host monitoring off; HA failover capacity below what admission control reserves; DRS recommendations waiting, or DRS faults; retreat mode without DRS; a yellow sensor; a host that needs a restart; a configuration issue (SSH on, ...); a yellow alarm; CPU from 85 %, memory from 90 %; a host's clock a minute or more off vCenter's, no NTP server set on it, or its NTP service stopped; vCenter's clock a minute or more off the AAP job's |
| **Low** | a host in maintenance mode; HA admission control off; DRS in manual mode - worth knowing, nothing to do now. Low never makes a cluster, a host or the report amber |
| **Blue (info)** | a host in standby (DPM) - not broken |

A one-host cluster without HA or DRS is fine, and so is a host in maintenance mode whose HA agent is
not configured (that is what maintenance mode does).

### Set up the report

1. **Templates > Create template > Create job template:**
   - Name: `VM - health report`
   - Inventory: any (the job runs on the AAP side)
   - Project: site-automation. Playbook: `playbooks/vm_health_report.yml`
   - Execution environment: your VMware one
   - Credentials: your **VMware vCenter** credential. A read-only vCenter account is enough.
   - Variables: `report_email_to: vmteam@yoursite.mil` (and `vmware_vcenters: [...]` for more
     vCenters, if not already in `all.yml`)
   - Save, then **Launch** it once and read the email.
2. **Schedules > Create schedule:** e.g. every day at 06:00 - or put it in front of the alarms report
   in workflow 18.

| Setting (template Variables) | Default | What it does |
|---|---|---|
| `vm_health_require_ha` | `true` | a cluster of 2 or more hosts without vSphere HA is a warning; `false` if that is on purpose |
| `vm_health_require_drs` | `true` | the same for DRS; `false` where DRS is not licensed (e.g. vSphere Standard) |
| `vm_health_cpu_warn_pct` / `vm_health_cpu_crit_pct` | `85` / `95` | CPU used (a host, or a cluster's hosts running VMs): amber from, red from |
| `vm_health_mem_warn_pct` / `vm_health_mem_crit_pct` | `90` / `95` | the same for memory |
| `vm_health_sensors` | `true` | read the hosts' hardware sensors |
| `vm_health_clock` | `true` | read each host's clock and NTP setting ("Times and clocks", below) |
| `vm_health_clock_warn_seconds` / `vm_health_clock_crit_seconds` | `60` / `300` | a host's clock this far off vCenter's, ahead or behind: amber from, red from |
| `vm_health_workers` | `8` | hosts asked at a time for their clock and their events ("Read speed", below) |
| `vm_health_host_timeout` | `20` | seconds to wait for one host's answer; past it the host is said as not read, not judged |
| `vm_health_events_days` / `vm_health_events_max` | `30` / `100` | how far back, and how many events at most, to read for a host not connected |
| `report_time_zone` | `""` (UTC only) | the times in that time zone too, e.g. `America/New_York` - best in `all.yml` (below) |
| `vm_health_fail` | `false` | `true` = the job shows **failed** on a critical problem, for a workflow |
| `vmware_datacenter` | (all) | one datacenter only |

### The cluster heat grid

On the report website (the atlas and brief looks) the health report opens with every host at a glance (1.65.0).

- **A row per cluster.** Each host is a card: its status icon and word, CPU and memory used, or why there is no number
  (not responding, maintenance). The status is the report's own: the host's worst problem.
- **Each cluster's lines.** CPU and memory used over `vm_heat_days` (30), the day's average, 0 to 100 %. Hover for
  the day and value. Fewer than two days: no line, and the row says so.
- **Since last week.** Hosts new to the not-OK list (marked **NEW** on their card), hosts back to OK, and CPU or
  memory that moved `vm_heat_change_pts` (5) points or more.
- **Hosts that are not OK** with how long each has been so, and **the numbers behind the lines**.
- **Boxes:** *Hosts not OK* (and a week ago), and the cluster whose CPU or memory moved most.

The email keeps its tables and adds the numbers and the boxes, not the grid. The workbook (`report_email_xlsx: true`)
adds *Clusters by day*, with an Excel trend line per row.

The history is this template's earlier runs (the job artifact `vm_heat`), read with the same "Red Hat Ansible
Automation Platform" credential as the strip of past runs. The report database keeps the points too when the template
has its credential ([REPORT_DATABASE.md](REPORT_DATABASE.md)).

When that history covers fewer than `vm_heat_days` days (a fresh install), the missing days come from vCenter's own
daily statistics. It is the reading *VM - capacity planning* uses, one batched read for all the clusters, in the heat
grid only.

- A saved run's point wins for the same day. *The numbers behind the lines* say which days came from vCenter.
- If vCenter's 1-day interval is turned off, or it returns nothing, one muted line says so. The lines are then as before.
- The job never fails for it.

| Setting | Default | What it does |
|---|---|---|
| `vm_heat` | `true` | the heat grid's sections |
| `vm_heat_days` | `30` | the lines' days |
| `vm_heat_change_pts` | `5` | a cluster's CPU or memory change in a week that is said |
| `vm_heat_history` / `vm_heat_history_runs` | `true` / `50` | read the history from this many earlier runs in AAP |
| `vm_heat_vcenter_history` | `true` | fill the days earlier runs lack from vCenter's own daily statistics; `false`: only the runs' points |
| `vm_heat_db` / `vm_heat_db_create` | `true` / `true` | keep the points in the report database, when the template has its credential |
| `vm_heat_db_timeout` / `vm_heat_db_keep_days` | `10` / `400` | seconds to connect; delete older points (`0`: never) |

**vCLS retreat mode** is read from vCenter's advanced settings
(`config.vcls.clusters.<cluster id>.enabled = false`). If the account may not read them, the report
says so in blue, and retreat mode still shows as vCenter's own alarm on the cluster.

### Read speed

Most of the read is one question to vCenter for every host at once. Two parts are asked **per host**, and
they are the slow ones on a large or busy vCenter:

- **Each connected host's clock** (`vm_health_clock`) - vCenter passes the question on to the host, so a
  host slow to answer is slow here.
- **When a host not connected lost vCenter** - its newest event of it, from vCenter's event database.

Both are asked `vm_health_workers` (8) hosts at a time, and one host's answer is waited for at most
`vm_health_host_timeout` (20) seconds: a host that takes longer is said as **not read** - "clock not read (no
answer in 20 s)" in its row, the Clock column `not read`, and a line in **How it was read** - never as a clock
problem, and the other hosts are read meanwhile. The events are read only for the last `vm_health_events_days`
(30) days, at most `vm_health_events_max` (100) per host, the newest: an outage older than that shows without
its "since".

The job's output says how long each stage took, in one line, e.g. `read in 41 s: hosts 3 s, clocks 22 s,
events 15 s, alarms 1 s` - a slow run says where it was slow. *hosts* is every datacenter, cluster and host with
their hardware sensors; *alarms* the triggered alarms. There is no limit on the whole read: a report that looks
complete but is not would be worse, so a stage that skipped a host says so, and the report's subtitle says
"not everything was read in time".

### Times and clocks

"The report says the host went down at 14:03, its log says something else" has three causes, and the
report shows each:

- **The time zone.** vCenter, ESXi and their log files (hostd, vmkernel, vobd, vpxd) keep UTC, and so does
  the report. The vSphere Client shows times in the browser's time zone, so 14:03 UTC is 10:03 there in
  New York in summer. Set the time zone people read the reports in, once, in `all.yml`:

  ```yaml
  report_time_zone: America/New_York        # a name as `timedatectl list-timezones` prints it
  ```

  Each time then shows in that zone first, then in UTC: `2026-10-25 10:03:12 EDT (14:03 UTC)`, with summer
  time as it was on that day. The VMware health and alarms reports use it; the ACT (GenAI) analysis keeps UTC.
  A name the execution environment does not know leaves UTC, and the report's subtitle says so.
- **Which event.** A host not connected shows **since** the newest event of it losing vCenter (not
  responding, connection lost, disconnected, shut down) - the time the vSphere Client's **Monitor > Events**
  shows for it. A triggered alarm's "since" is when the alarm turned that colour, which can be later.
- **The host's clock.** A host writes its own logs by its own clock, vCenter its events by vCenter's: a host
  3 minutes behind logs the disconnection 3 minutes "before" vCenter's event. The **Clock** column shows each
  connected host's clock against vCenter's (`+` ahead, `-` behind, `?` = vCenter would not say, `not read` = no
  answer in `vm_health_host_timeout`). From
  `vm_health_clock_warn_seconds` (60) it is amber, from `vm_health_clock_crit_seconds` (300) red - Active
  Directory logins to a host fail from 5 minutes off. No NTP server set on a host, or its NTP service stopped,
  is amber: fix it under **Host > Configure > System > Time Configuration**. vCenter's own clock is compared
  with the AAP job's: a minute or more apart is amber, as one of them is off.

### Single sign-on and OCSP (vCenter 8.0)

Every user and every job logs in to vCenter through its single sign-on. When SSO breaks - a service
stopped, the STS signing certificate expired, the identity source lost its domain controllers - nobody
can log in. The health report has a section **Single sign-on and OCSP** (`vm_sso: true`, the default),
and the **outage watch** asks every run whether SSO is down *now* (`vm_watch_sso`):

| What | Severity | Health report | Watch |
|---|---|---|---|
| An SSO service in `vm_sso_services` (sts, lookupsvc, trustmanagement, vmdird, vmafdd) not started | critical | yes | yes |
| The test domain account cannot log in to vCenter | critical | yes | yes |
| The credential's own login refused (single sign-on, or the credential) | critical | yes | yes |
| The STS signing certificate expired, or expires within `vm_sso_sts_crit_days` (14) | critical | yes | - |
| ... within `vm_sso_sts_warn_days` (60) | warning | yes | - |
| ... within twice `vm_sso_sts_warn_days` (120) | low (listed, not counted) | yes | - |
| An OCSP responder (`site_ocsp_certs` or `vm_sso_ocsp`) does not answer, answers not successful, stale, or not good, or its address or issuer could not be read from the certificate | `vm_sso_ocsp_severity` (critical; or warning, low) | yes | yes, not when low |
| The CRL of a certificate there cannot be downloaded, is not a CRL, is not the CA's (issuer or signature), is stale (its next update passed), or lists the test certificate | `vm_sso_crl_severity` (warning; or critical, low) | yes | no |

The section also lists each vCenter's identity providers. Only reads reach vCenter.

**The test login.** The surest proof that domain users can log in: a domain account logs in to vCenter
each run and logs out again. Create an AD account for it (not a person's), give it **Read-only** on
vCenter's root without propagating (or nothing: a login that is authenticated but has no permission
still proves SSO works), and a **vCenter SSO test account** credential
(`aap/credential_types/vcenter_sso_test.yml`) on the health report and the watch templates. Without it,
there is no login test.

**OCSP.** Smart card (CAC) logins to vCenter check each card's certificate with an OCSP responder: when
it does not answer, they fail. Put a certificate the responder knows - any user's, from a smart card or
the PKI's site - in your repository as a PEM file (it is not a secret), and name it in `all.yml`:

```yaml
site_ocsp_certs: [files/ocsp/test-user.pem]     # playbooks/files/ocsp/test-user.pem; the network performance report uses it too
```

The responder's address and the certificate of the CA that issued it are read from the certificate
itself (its *Authority Information Access*: every DoD certificate names its OCSP responder and where its
CA's certificate is); the CA's certificate is downloaded from the AAP node. When the AAP node cannot
reach that address, put the CA's certificate after the user's in the same file. Commit the files: the
repository's `.gitignore` leaves out `*.crt` and `*.pem` except in `playbooks/files/ca/` and (since 0.31.1)
`playbooks/files/ocsp/` - elsewhere, or with an older `.gitignore`, add them with `git add -f`. Then push and sync
the project in AAP. `vm_sso_ocsp`, when
set, is used instead - to give an address or an issuer yourself, or ask another responder:

```yaml
vm_sso_ocsp:
  - cert: files/ocsp/test-user.pem       # the address and issuer from the certificate
  - url: http://ocsp2.example.mil        # or all three given
    cert: files/ocsp/test-user.pem
    issuer: files/ocsp/issuing-ca.pem
```

With a certificate, each run sends a real OCSP request and reads the answer: it must be
successful, the certificate **good**, and the answer fresh (its next update not passed). With a `url`
only, it is sent an OCSP request about a made-up certificate, as a smart card login's would be: any OCSP
response ("unauthorized", usually) is the responder up. No answer, an HTTP error, or an answer that is not
OCSP is the problem. (A plain GET or `curl -I` proves less: some responders close a bare GET unanswered.) The responders are asked from the AAP node; vCenter itself must reach
them too (a proxy or firewall between vCenter and the responder is not seen from here).

**CRL.** vCenter checks a smart card's certificate against its CA's CRL when OCSP does not answer (or
only by CRL, when set so). For every entry with a certificate, the health report also downloads that
CA's CRL - from the certificate's CRL Distribution Point, or `crl_url` in a `vm_sso_ocsp` entry - from
the AAP node, each address once, and checks that it is a CRL issued and signed by the CA, that it is
fresh (its next update not passed: vCenter refuses cards it cannot check against a current CRL), and
that the test certificate is not on it. The row shows how many certificates it lists, its size and its
next update. A failing CRL is a warning (`vm_sso_crl_severity`), since OCSP still answers logins; the
outage watch never downloads it (DoD CRLs are tens of MB). `vm_sso_crl: false` turns it off; `crl: false`
in one entry skips that one; `vm_sso_crl_timeout` (120 s) and `vm_sso_crl_max_mb` (200) bound the download.

The account of the **VMware vCenter** credential reads the services (read access to the appliance) and
the STS certificate (CertificateManagement.Administer, read); what it may not read is listed in the
section's notes, not as a problem. `vm_sso: false` turns it all off.

### Network drops and errors

A NIC or uplink at its limit, a bad cable or SFP, a VM whose guest cannot keep up: they drop packets
long before anything is down. The health report has a section **Network drops and errors**
(`vm_net_drops: true`, the default): every connected ESXi host and every powered-on VM that dropped
packets or had network errors, received and sent, by NIC (a host's `vmnic0`, a VM's `Network adapter 1
(its port group)`). Only those with a drop or an error are listed; the text above the table says how
many were read.

| What | Severity |
|---|---|
| a host or VM dropped `vm_net_drops_warn_per_hour` (100) packets an hour or more, received + sent | warning |
| a host or VM had `vm_net_errors_warn_per_hour` (10) network errors an hour or more | warning |
| a vCenter whose counters could not be read (its health could) | warning |

Never critical: drops slow things down, they do not stop them, so `vm_health_fail` does not fail on them.

**Where the counts come from, and vCenter's statistics level.** The counts are vCenter's performance
counters `net.droppedRx`, `net.droppedTx`, `net.errorsRx` and `net.errorsTx` - the same as the host's and
the VM's network charts in the vSphere Client. They are not in the logs vCenter and the hosts send to a
syslog server or SIEM: vCenter keeps them in its own database. vCenter keeps them for the **past day**
only when its 5-minute statistics are at **level 2** or more; the default is level 1. The section says,
for each vCenter, what it read:

- **Level 2 or more:** the past `vm_net_drops_hours` (24) hours - the totals of each host and VM (by NIC
  from level 3).
- **Level 1:** the **last hour**, from the hosts' real-time statistics (ESXi keeps every counter for an
  hour), by NIC, with a note on how to raise the level. A daily report then sees only the hour before it
  ran.

To check or raise the level: vSphere Client > the vCenter > **Configure > Settings > General > Edit >
Statistics**. The row whose interval duration is **5 minutes**: set its statistics level to **Level 2**.
The dialog shows the database size it estimates before you save; level 2 adds more counters for every
host and VM, kept a day at 5 minutes (and longer at the coarser intervals only if you raise those too -
not needed here). Check vCenter's database partition has room (the appliance's management page, port
5480 > Monitor > Disks, `/storage/seat`).

| Setting (template Variables) | Default | What it does |
|---|---|---|
| `vm_net_drops` | `true` | read the drops and errors (`false` = no network section) |
| `vm_net_drops_vms` | `true` | the powered-on VMs too (`false` = the hosts only, quicker with thousands of VMs) |
| `vm_net_drops_hours` | `24` | hours to read when vCenter keeps the past day (at most 24) |
| `vm_net_drops_warn_per_hour` | `100` | dropped packets an hour, received + sent, of one host or VM: a warning from |
| `vm_net_errors_warn_per_hour` | `10` | network errors an hour of one host or VM: a warning from |

The account of the **VMware vCenter** credential needs nothing more: read-only reads the statistics.
The Linux guests' own interface counters are in the network performance report
([NETWORK_PERF.md](NETWORK_PERF.md)): there the drops are counted inside the guest, here at the host.

## VMs created: the weekly report

The read-only **VM - VMs created report** answers "how many VMs were created this past week?" for
every vCenter (the credential's and `vmware_vcenters`): the count up front, then each VM.

| Section | What is in it |
|---|---|
| On top | VMs created, of them by AAP from tickets, deleted since; vCPU, memory and disk added |
| VMs created, oldest first | when (UTC), the VM, **by whom**, **how** (deployed from template X, cloned from Y, created new), the **ticket** when the AAP deploy built it, cluster, folder, vCPU, memory, disk, operating system, power |
| By whom | each person (account) and how many VMs - and how many of them came from tickets |
| By day | how many VMs each day |
| Created and deleted since | VMs created in the week that are gone now (counted on top too), and when they were deleted |

The subject says it in one line, e.g. `[AAP] VMware: 5 VMs created in the last 7 days (3 by AAP from
tickets, 1 deleted since)`.

- **When:** the VM's own creation date (vSphere 6.7 and later), else its creation event. **By whom and
  how:** vCenter's events. vCenter keeps events for a limited time (often 30 days): a week is well
  inside that. A VM whose event is gone still counts, by its date, with "By" empty.
- **The window** is the last `vm_created_days` (7) days up to the moment the job starts. Run every
  Friday at noon, each report covers about Friday noon to Friday noon (a job that starts a minute late
  moves the window by that minute).
- **The ticket** comes from the notes the deploy writes on each VM - their first line, *"INC0012345 -
  built 2026-10-20"*, and *"Template: ..."* under it (VMs built by older releases: *"Deployed from ... for
  INC... by ..."*); a VM built by hand has none. Templates are not counted.

### Set up the report, every Friday at noon

1. **Templates > Create template > Create job template:**
   - Name: `VM - VMs created report`
   - Inventory: any (the job runs on the AAP side)
   - Project: site-automation. Playbook: `playbooks/vm_created_report.yml`
   - Execution environment: your VMware one
   - Credentials: your **VMware vCenter** credential. A read-only vCenter account is enough (it reads
     the VMs and the events).
   - Variables: `report_email_to: vmteam@yoursite.mil` (and `vmware_vcenters: [...]` for more
     vCenters, if not already in `all.yml`)
   - Save, then **Launch** it once and read the email.
2. **Schedules tab > Create schedule:**
   - Name: `Weekly - VMs created`
   - Start date/time: the next Friday, **12:00**, and **Time zone: your site's** (not UTC - so 12:00 is
     your noon)
   - Repeat frequency: **Week**, every **1** week, on **Friday**
   - Save. The schedule's next run shows on the template's Schedules tab.

| Setting (template Variables) | Default | What it does |
|---|---|---|
| `vm_created_days` | `7` | the window: the last this many days (e.g. `14` for a report every other Friday, `30` for a monthly one) |
| `vmware_datacenter` | (all) | one datacenter only |

## Alarms: the report, and ACT's analysis

Two read-only jobs. The **report** shows what is wrong in vCenter now and what happened in the last
24 hours. The **ACT analysis** has ACT (the AI assistant) work out the likely cause and the fix of
each of those problems, and say how sure it is. Neither changes anything.

### What the report shows

| Section | What is in it | Colour |
|---|---|---|
| Triggered alarms | the alarms vCenter shows now on vCenter itself, the datacenters, clusters and hosts: severity, object, alarm, since when, acknowledged by whom | red = critical, amber = warning |
| Alarms that fired in the last 24 h | every alarm that turned yellow or red in the window, one row per alarm and object: how many times it went red and yellow, first and last change, and how it is now - still on, or cleared since (an alarm that comes and goes is worth a look too) | red / amber = still on, Low = cleared |
| SolarWinds alerts on the same hosts (1.113.0) | SolarWinds' active alerts on the hosts and VMs, VIM's status, and the vCenter alarm on the same object. Only with the Report database credential ([SOLARWINDS_REPORTS.md](SOLARWINDS_REPORTS.md)) | red / amber |
| Host connection | hosts not connected to vCenter now (State now says "in maintenance" too), and hosts that lost the connection in the last 24 h and came back | red / amber |
| Failed logins | wrong user name or password: one row per user, source address and server, with the count and the first and last time | amber; red from 10 failures |
| Virtual machine events | guest shutdowns and restarts, power-offs, resets, HA restarts and failures, and who did it | blue = someone did it, amber = HA or nobody, red = a failover or power-on failed |
| Other errors and warnings | every other error and warning event; the same event on the same object counted once | red = error, amber = warning |
| Configuration issues | what vCenter shows as configuration issues (SSH left on, HA problems, ...) | amber |
| All hosts | every host: connection, maintenance mode, ESXi version and build, hardware, its alarms and its errors / warnings | red / amber row; Low = in maintenance |

On top: the counts in coloured boxes. The subject says the most important ones, e.g.
`[AAP] VMware alarms report: 1 critical, 2 warning alarm(s), 47 failed login(s) (events: last 24 h)`.

### Set up the report

1. **Templates > Create template > Create job template:**
   - Name: `VM - alarms report`
   - Inventory: any (e.g. your VMware one: the job runs on the AAP side)
   - Project: site-automation. Playbook: `playbooks/vm_alarm_report.yml`
   - Execution environment: your VMware one (this job needs only pyVmomi, which it has)
   - Credentials: your **VMware vCenter** credential. A read-only vCenter account is enough. Optional (1.113.0): the
     **Report database** credential, for SolarWinds' alerts on the same hosts.
   - Variables: `report_email_to: vmteam@yoursite.mil`
   - Save.
2. **Schedules > Create schedule:** e.g. every day at 06:00.

| Setting (template Variables) | Default | What it does |
|---|---|---|
| `vm_alarm_hours` | `24` | the events of the last this-many hours (168 for a weekly report; 0 = alarms and hosts only) |
| `vm_alarm_types` | `[vcenter, datacenter, cluster, host]` | whose alarms; add `vm`, `datastore` or `network` for theirs too |
| `vm_alarm_login_critical` | `10` | this many failed logins of one user from one place, or more, is red |
| `vm_alarm_fail` | `false` | `true` = the job shows **failed** on a critical alarm or a host not connected, for a workflow |
| `vmware_datacenter` | (all) | one datacenter only |

### The ACT analysis

**What you get:** an email "VMware alarms ACT analysis". First "What to do first", then one row per
problem (P1, P2, ...): severity, object, the problem, the **likely cause**, the evidence, the **fix**
and a **confidence**. The confidence is ACT's own estimate, from 0 to 100: green 80 and up (the
evidence shows it), amber 50-79 (likely), red under 50 (a guess: check first). These are likely
causes, not certain ones: check before you change anything. ACT runs no command and changes nothing.

1.113.0: with the **Report database** credential, ACT also reads SolarWinds' alerts on the same hosts and VMs, and their
switch ports' events. Its evidence names the tool of each line. *What ACT was given from SolarWinds* lists them, folded,
at the end ([SOLARWINDS_REPORTS.md](SOLARWINDS_REPORTS.md)).

**Where ACT runs, and what about the hosts?** ACT runs inside this job's execution environment, on
the AAP server (or the execution node that runs the job). Not on the ESXi hosts, not on the VMs. So:

- The **ESXi hosts need nothing**: no Python, no network path to ACT.
- **Python** is in every execution environment (Ansible itself runs on it; ACT needs 3.6 or later).
- The **AAP node must reach the model's address over HTTPS** (port 443): `https://api.genai.mil` for
  GenAI.mil, or your `site_act_url`. The job checks this first and says plainly when it cannot:
  - *"cannot reach the model ... Open HTTPS ... or set a proxy"*: ask for a firewall rule from the
    AAP node to that address, or set your proxy in `playbooks/group_vars/all.yml`:
    `site_act_env: {HTTPS_PROXY: "http://proxy.yoursite.mil:8080", NO_PROXY: "localhost,.yoursite.mil"}`
  - *"Its certificate is not trusted"*: the execution environment does not trust the model's
    certificate authority. Put that CA certificate (public, `.pem`) at
    `playbooks/files/ca/model-ca.pem`, add `site_act_ca: "{{ playbook_dir }}/files/ca/model-ca.pem"`
    to `all.yml`, and add the line `playbooks/files/ca/` to `.site-local` (so an update keeps it).

**Privacy:** before anything leaves, ACT replaces host, cluster, datacenter and VM names, IP
addresses and user names with placeholders, and puts the real names back into its answer.

**Set it up:**

1. **The key.** If your other ACT jobs have an **ACT model key** credential, use it. If not: create
   the credential type from `aap/credential_types/act_model_key.yml`, then a credential of that type
   with your GenAI.mil (or Ask Sage) key ([SECRETS.md](SECRETS.md)).
2. **Templates > Create template > Create job template:**
   - Name: `VM - alarms ACT analysis`
   - Inventory, project, execution environment: as for the report. Playbook: `playbooks/vm_alarm_act_analysis.yml`
   - Credentials: **VMware vCenter** and **ACT model key** (both)
   - Tick **Prompt on launch** next to **Job type** (for the dry run)
   - Variables: `report_email_to: vmteam@yoursite.mil`
   - Save. The provider and model are your usual ACT settings (`site_act_provider`, `site_act_models`
     in `all.yml`); the default is GenAI.mil.
3. **First run, as a dry run:** Launch, Job type **Check**. It reads vCenter, lists the problems it
   would give ACT, and calls nothing. Then launch it normally.

**Both in one go:** a workflow with `VM - alarms report`, then `VM - alarms ACT analysis` linked
with **Always**. Each sends its own email. Or schedule just the ACT analysis: its email lists every
problem too.

**Green or red:** nothing wrong = ACT is not called and no email is sent
(`vm_alarm_act_email_if_none: true` sends one anyway). The job is **red** when ACT could not run (no
key, no network, an ACT error): the email still lists the problems, and says why.

| Setting | Default | What it does |
|---|---|---|
| `vm_alarm_act_max_items` | `40` | give ACT at most this many problems, the most severe first (the rest are listed as not analyzed) |
| `vm_alarm_act_batch` | `site_act_batch` (5) | problems per question to ACT: 15 problems are three questions of 5, each with only its problems' evidence, in one report. A long answer about many problems is what a gateway or proxy cuts off, or what runs past the model's time. `0` = all in one question (before 0.31.1) |
| `vm_alarm_act_config_issues` | `true` | configuration issues too |
| `vm_alarm_act_check_url` | `true` | check that the AAP node can reach the model first |
| `vm_alarm_act_model_timeout` | `site_act_model_timeout` (600) | seconds the model may take for its answer (a `GENAI_TIMEOUT` in `site_act_env` wins) |
| `site_act_timeout` | `1200` | seconds the whole ACT run may take (keep it above the model's) |

## Outage watch: what is down or hung right now

`playbooks/vm_outage_watch.yml`, every 5 to 15 minutes, in a workflow before the ServiceNow tickets job. It
reads only what means an outage: hosts not responding, HA agents isolated, datastores not accessible, all
paths down and device loss, HA restarts and failures, VMs waiting on a question, and hung VMs. A VM is hung
only when it has no guest heartbeat AND does not answer a ping (or `vm_watch_probe_port`) from the AAP node,
in every check of the run. A clean run is one line, with no email. Watch only: it restarts nothing, and lists the
hung VMs a later phase would restart, so the false alarms can be counted first. Everything - what it
reads, the settings, the workflow, the phase 2 plan - is in [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md).

The watch groups CPU and memory usage alarms by kind and lists the affected names. It hides yellow by default.
Set `vm_watch_usage_show_yellow: true` to see yellow as a warning. Red counts as critical after
`vm_watch_usage_min_minutes` (15) continuous minutes inside the window, measured from a triggered alarm
or paired color changes. Set the watch window at least as long as the threshold for red to qualify.
An unknown red duration stays hidden. Hidden changes leave the email-on-change
decision alone. Adjust the case-insensitive name fragments in `vm_watch_usage_alarms`
(default `[CPU usage, memory usage]`) to tune which alarms follow this rule.

**The outage review** (1.66.0): launched with `vm_watch_review: true`, the same job draws one time line of what
vCenter and ServiceNow recorded - alarms, host events, tickets, ACT's notes - with the first signal, the time from
it to the ticket, and how long a host was down. Read-only, no new job template:
[Review an outage](VM_OUTAGE_WATCH.md#review-an-outage-the-time-line).

## Ask a question: plain words, read-only

`playbooks/vm_ask.yml`, on demand. Someone types a question in the survey's box, for example *all VMs in the
acas folder in all vCenters*, *VMs on datastores under 10% free* or *snapshots older than 7 days on hosts in
maintenance mode*. GenAI turns it into a query of the job's own form, which is checked against a whitelist.
The job reads every vCenter and answers, with joins across VMs, hosts, clusters, datastores, snapshots and
alarms. It only reads: a question that asks to restart, delete, move or change anything is refused before
GenAI sees it. The setup, the survey, what you can ask about and the query are in [VM_ASK.md](VM_ASK.md).

## Capacity planning: overall and per cluster

`playbooks/vm_capacity_report.yml` answers "how much room is left, and for how long?" - for all
clusters together and for each cluster. It only reads. The history comes from **vCenter's own
daily statistics** (it keeps a year of them at the default statistics level), so it works from
the first run: nothing has to be collected first.

### What the report shows

The top of the report (1.57.0) is the **runway board**: which limit each cluster reaches first, and how that forecast
moved since last month. The title names the first limit (`SITEA-VDI storage reaches 90% around Jan 2027, 2 months sooner
than last month`). Four tiles come first: **First to fill**, **Moved closer**, **Biggest move** and **Moved further out**.

| Section | What it shows |
|---|---|
| **Runway: the first limit per cluster** | per cluster: its first limit (CPU, memory or storage, in months and around which month), how it moved since last month, and each resource's used % now with its runway; on the website a line of the used % each day for 90 days above a runway bar |
| **Runway: datastores** | the same for each shared datastore, the one that reaches 90 % first on top: the first `vm_capacity_top_datastores` (10) on the page, every one in the workbook |
| **The numbers behind the lines** | the used % 90, 60 and 30 days ago and now, per cluster and resource and per datastore; in the workbook the lines too, as Excel sparklines (CPU, memory and storage trend per cluster, a trend per datastore and per row here; 1.62.0) |
| **Overall** | all clusters together: CPU and memory capacity, used, used with a host down in each cluster, growth per month and the days until the target - written `to 80% N-1`: 80 % of what is left with a host down, not full hosts; hosts usable and **hosts recommended** (now, and within 12 months); vCPUs per core and room for more VMs; shared storage with its growth and runway |
| **Clusters: CPU and memory** | per cluster: hosts usable, CPU and memory used, **memory used if the biggest host fails** (N-1: the cluster must still run everything), vCPUs per core, VMs and their average size, memory growth, **memory runway** (days and date until memory reaches `80% N-1`, the target with a host down - not until the hosts are full), **room for more VMs** of the average size (and what limits it), **hosts recommended**, VMs added / removed in the last 30 days |
| **Clusters: storage** | per cluster, its shared datastores together: capacity, free, used, provisioned (thin disks at full size), growth, days until 85 % and until full |
| **Datastores: runway** | each shared datastore, the one that fills first on top: growth, days (and date) until 85 %, 90 % and full, and how well a straight line fits its history |
| **Math vs GenAI** (with `vm_capacity_act: true`) | for every item, the job's runway (the math) next to ACT's own estimate (GenAI), whether they agree, ACT's recommendation and reasoning, and its confidence |
| **Hosts per cluster** | every host: state, cores, CPU and memory used, VMs - an unbalanced cluster shows here |

**The bands of a runway:** critical (at most `vm_capacity_runway_crit_days`, 30), warning (at most
`vm_capacity_runway_warn_days`, 90), **Low** (at most twice the warn days: worth knowing, nothing to do now) and OK. The
edges are the tables' own: a runway of exactly 30 days is critical in both.

**Since last month** needs no stored history. The job fits the same straight line on the samples up to 30 days ago (the
same 90-day window), works out the runway from then and compares the two dates. With too few samples a month ago it says
"no forecast a month ago"; the line under each cluster says only what the numbers show: the growth a month, the fit, a
step on a day.

**The website and the email:** the lines, the bars and the hover tips need the report website's atlas or brief look
(`report_web_theme`, [WEB_REPORTS.md](WEB_REPORTS.md)). The email, and the website in the email looks, show the same board
as a table with the numbers table under it; the workbook (`report_email_xlsx`) has every datastore.

**Hosts recommended** is a count of hosts of the cluster's average size (cores, memory) that keeps
memory and CPU at their targets (80 %) with one host down - for example `1 now (memory 59% on
average then); 2 within 12 months`. "Within 12 months" applies the current growth. It is a
sizing guide in hosts, not a list of models.

**How the runway is worked out:** a straight line through the last 90 days of vCenter's daily
values (memory consumed, CPU used, datastore space used), continued at that rate until it reaches
the limit. It assumes the last 90 days repeat. Growth usually comes in jumps (VMs deployed in
batches): a 30-day window turns one build-out into the rate and reads "9 days to full" when it is
months, so the default fits 90 days, which averages the batches out (`vm_capacity_trend_days: 30`
reacts faster to a real change of rate). "Not growing" means the line is flat or falling. The
**trend fit** (R²) says how straight the history is: poor means jumps (VMs moved, snapshots deleted,
a datastore grown), and the runway is a rough guide then.

**Low** (1.56.0) - worth knowing, nothing to do now, always with the word in the cell: a runway up to twice
`vm_capacity_runway_warn_days`, hosts recommended *within* the months (none now), a poor trend fit, provisioned
over 150 % (thin disks), a host in maintenance mode, and hosts usable below the total when the others are in
maintenance. Low never makes a cluster, a datastore or the report amber.

**What the cluster runway runs to:** `80% N-1`, written in every cell - 80 % of the memory (or
CPU) left with one host down, not 100 % of what is installed. A cluster at 65 % used today can be at
76 % with its biggest host taken out of the math, so `9 days (2026-11-06) to 80% N-1` means nine
days until that figure crosses 80 % - the point at which the cluster can no longer lose a host and
stay under its target - not nine days until the hosts are full. `80% N-1 reached` is a cluster past
that point today. Datastore runways are plainer: to 85 %, to 90 % and to full.

### Math vs GenAI

With `vm_capacity_act: true`, ACT (the AI assistant, GenAI.mil or Ask Sage) reads the same numbers
and makes **its own estimate** for the overall picture, each cluster and each datastore: when it needs
action (in days), what to do, why, and how sure it is. The report puts the two side by side:

| Math (straight line) | GenAI (ACT) | Agreement |
|---|---|---|
| 102 days (90% full) | 55 days | GenAI 47 days sooner |
| 0 days (memory 80% N-1) | 0 days | agree |

They **agree** when they are within 30 days or 25 % of each other. Where they differ, read ACT's
reasoning (a recent jump, a limit that comes first, a poor fit), and plan for the sooner one. ACT
states needs in hosts, cores, GB and TB, and timing in days or months. It runs on the AAP side and
runs no command (as in "The ACT analysis" above: the same key, URL, proxy and CA settings).

### Set it up

1. **Templates > Create template > Create job template:**
   - Name: `VM - capacity planning`
   - Inventory: any (e.g. your VMware one). Project: site-automation. Playbook: `playbooks/vm_capacity_report.yml`
   - Execution environment: your VMware one. Credentials: **VMware vCenter** (read-only is enough)
   - Tick **Prompt on launch** next to **Variables** (to try one cluster)
   - Variables: `report_email_to: vmteam@yoursite.mil`
   - Save. Launch it once and read the report.
2. **Per cluster:** the same report for one or a few clusters - Variables
   `vm_capacity_clusters: [PROD-CL01]` (`*` works: `[PROD-*]`). A second template with that
   variable gives each cluster its own report.
3. **GenAI's estimate (optional):** add the **ACT model key** credential to the template, and
   `vm_capacity_act: true` to its Variables. Launch.
4. **Schedule:** **Schedules > Create schedule**, e.g. every Monday at 07:00 (your time zone).

| Setting | Default | What it does |
|---|---|---|
| `vm_capacity_clusters` | `[]` (all) | only these clusters |
| `vm_capacity_failover_hosts` | `1` | hosts down to plan for (`N-1` in the report); a larger HA admission control failover level wins |
| `vm_capacity_mem_target_pct` / `_cpu_target_pct` | `80` / `80` | memory / CPU used at most this, with those hosts down |
| `vm_capacity_vcpu_per_core_max` | `4` | vCPUs per physical core (amber from here) |
| `vm_capacity_storage_warn_pct` / `_crit_pct` | `85` / `90` | datastore used % (the storage runway is to 90 %) |
| `vm_capacity_runway_warn_days` / `_crit_days` | `90` / `30` | a runway shorter than this is amber / red; up to twice the warn days (180), Low |
| `vm_capacity_horizon_months` | `12` | "hosts recommended within N months" |
| `vm_capacity_trend_days` / `vm_capacity_history_days` | `90` / `120` | the days the trend is fitted on / read: 90 averages growth that comes in batches; 30 reacts faster to a real change of rate |
| `vm_capacity_include_local_datastores` | `false` | count a host's own datastores too |
| `vm_capacity_top_datastores` | `10` | datastores on the runway board (the first to fill first); the workbook has all |
| `vm_capacity_act` | `false` | GenAI's estimate next to the math |
| `vm_capacity_act_batch` | `site_act_batch` (5) | items per question to ACT: 30 items are six questions, each with the whole evidence (an estimate needs the overall numbers) and asking about its 5 items; `0` = all in one question |
| `vm_capacity_fail` | `false` | `true` = the job shows failed when a cluster or datastore is critical |

## Deploy a VM from a ServiceNow ticket

Four templates make up the VM deploy from a ServiceNow ticket - a change, its task, an incident or a catalog task:

| Job template | Playbook | What it does |
|---|---|---|
| VM - deploy from ServiceNow ticket | `playbooks/vm_deploy_from_ticket.yml` | reads the ticket, checks the request against your rules, builds each VM from a template, writes the result on the ticket. Check = a dry run |
| VM - deploy from ServiceNow ticket (workflow) | - (a workflow) | the deploy as *propose*, a person's approval, then *build* - one launch |
| VM - pick up deploy tickets | `playbooks/vm_deploy_poll.yml` | on a schedule: starts the workflow for each new VM request ticket. Builds nothing itself |
| VM - deploy settings finder | `playbooks/vm_deploy_inventory.yml` | read-only: your clusters, templates, datastores and folders, with the lines to paste |

**Its complete guide is its own document:** [VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md), also a PDF -
`guides/Site-Automation-VM-Deploy-Guide.pdf`. It has the setup in AAP step by step (the execution
environment, the vCenter role and its privileges, the credentials, the job template and its survey, the
approval workflow, the scheduled pickup, the server's service and its AAP inventory, launching from
AAP's API), how a run works, what requesters write, where each VM goes (sites, name rules, automatic
placement, empty templates for MECM or kickstart), ready-made configurations, every message and what to
do, where the logic lives - and every `vm_deploy_*` setting with its default, an example and when to set it.

## Trust stores: vCenter's trusted roots and the ESXi hosts' trusted CAs

The *VMware - trust store report* (`playbooks/vmware_trust_report.yml`, a *VMware vCenter* credential,
no inventory) reads vCenter's trusted root store (the same list as Administration > Certificates >
Trusted Root Certificates; the account needs *Certificate Management > Manage* for the API call) and
each ESXi host's trusted CA certificates (`vmware_trust_esxi: false`: vCenter only), and says which
hold a compromised or dropped certificate authority - the same list as the trust check on the Linux
hosts. Read-only; a hit fails the job; emailed as the other VMware reports. With `check_trust_remove:
true` the chain is deleted from vCenter's trusted roots and each ESXi host's trusted CA list is
replaced without it (Check mode shows what would go). [TRUST_STORES.md](TRUST_STORES.md).

## ESXi security settings (every night): SSH off, timeouts, lockdown - and the vCenter appliance's access

One job, `playbooks/esxi_security.yml`, sets these on every ESXi host, through vCenter:

| What | Setting | Default |
|---|---|---|
| **SSH** off: the service stopped, and set to start manually | `esxi_security_ssh` | `disabled` (`enabled`, or `""` = leave it) |
| **ESXi Shell** off (the host's local shell, a separate service from SSH): the same | `esxi_security_shell` | `disabled` (`enabled`, or `""` = leave it) |
| **Timeouts** at 600 s (10 minutes): SSH and the ESXi Shell stop by themselves 600 s after someone starts them (`UserVars.ESXiShellTimeOut`), and an idle SSH or shell session is logged out after 600 s (`UserVars.ESXiShellInteractiveTimeOut`) | `esxi_security_settings` | those two, at `600` |
| **Lockdown mode normal**: the host is managed only through vCenter; the DCUI (the host's console) still works | `esxi_security_lockdown` | `normal` (`disabled`, or `""` = leave it). **strict is refused**, and a host already in strict is left alone |

**The vCenter appliance itself** (since 0.68.0) - its VAMI's Access page (`https://<vcenter>:5480` > Access) - on
every vCenter of the job, when you set one (all are `""` by default, so nothing changes until you do):

| VAMI says | Setting | Values |
|---|---|---|
| SSH Login | `esxi_security_vcsa_ssh` | `disabled`, `enabled`, or `""` = leave it |
| DCUI (the appliance's console screen) | `esxi_security_vcsa_dcui` | the same |
| Console CLI (the appliance shell on its console) | `esxi_security_vcsa_consolecli` | the same |
| Bash Shell | `esxi_security_vcsa_shell` | the same; turned on, it turns itself off after `esxi_security_vcsa_shell_timeout` seconds (3600) |

```yaml
esxi_security_vcsa_ssh: disabled       # SSH off every night, as on the hosts
esxi_security_vcsa_shell: disabled
# DCUI and Console CLI left as they are: the console is the way in when the network is not
```

No new credential: the job uses its **VMware vCenter** credential through vCenter's API (`/api/appliance/access`,
vCenter 7 and 8; `/rest` on 6.7). Its account must be in the single sign-on group
**SystemConfiguration.Administrators** (administrator@vsphere.local is); otherwise vCenter answers 403, the report
says so for that vCenter, and the job fails after the hosts are done. Each setting is read back after it is set. The
report has a section **vCenter appliance access** (each setting before, what changed) and the email goes out when
one changed or failed, as for the hosts.

It changes **only what differs**: a host that already matches is not touched. So it is safe to run
every night: it puts back whatever someone changed (SSH turned on, a timeout changed, lockdown
turned off) and the email says which host and what. A dry run (Check) changes nothing and lists
what it would change. Hosts not connected to vCenter are skipped and listed.

**Another timeout?** `esxi_security_settings` is a list of advanced settings, name: value. Add
or remove lines, e.g. the DCUI and Host Client idle timeouts:

```yaml
esxi_security_settings:
  UserVars.ESXiShellTimeOut: 600
  UserVars.ESXiShellInteractiveTimeOut: 600
  UserVars.DcuiTimeOut: 600
  UserVars.HostClientSessionTimeout: 600
```

### Before the first real run: who logs in to the hosts directly?

Lockdown mode **blocks direct logins** to the hosts: SSH, the Host Client
(`https://<host>/ui`), and any tool that connects to a host instead of vCenter. Most often that is
the **vulnerability scanner** with ESXi credentials, and sometimes a monitoring or backup tool. Ask
those teams first. For each such account, add it to the host's **exception users**: the job adds
them **before** it turns lockdown on, and never removes one.

```yaml
esxi_security_lockdown_exception_users: [svc_scanner, svc_monitor]
```

Exception users must be **local accounts on the host**, or **Active Directory accounts with their
own permission on the host**. A `vsphere.local` account or an AD group does not work. Your vCenter
service account for AAP is not affected: lockdown keeps vCenter's access.

### Set it up

1. **The vCenter account** needs the privileges in "Before you start", step 2 (the ESXi security
   settings row), on the hosts or their cluster.
2. **Templates > Create template > Create job template:**
   - Name: `ESXi - security settings`
   - Inventory: any (e.g. your VMware one). Project: site-automation. Playbook: `playbooks/esxi_security.yml`
   - Execution environment: your VMware one. Credentials: your **VMware vCenter** credential
   - Tick **Prompt on launch** next to **Job type** (for the dry run) and next to **Variables**
     (to try it on one host)
   - Variables: `report_email_to: vmteam@yoursite.mil` and, if you have them,
     `esxi_security_lockdown_exception_users: [...]`
   - Save.
3. **Dry run:** Launch, Job type **Check**. Read the report: every host and what it would change.
4. **One host for real:** Launch, Job type **Run**, Variables `esxi_security_hosts: [esx01.yoursite.mil]`.
   Check the host in the vSphere Client: **Configure > System > Services** (SSH and ESXi Shell
   stopped, policy Start and stop manually), **Advanced System Settings** (the two timeouts), **Security Profile >
   Lockdown Mode** (Normal). Have the scanner team run a scan of it.
5. **All hosts:** Launch again without `esxi_security_hosts`.
6. **Every night at midnight:** the template's **Schedules** tab > **Create schedule**:
   - Name: `Nightly 00:00`
   - Start date: tomorrow, start time **00:00**
   - **Time zone: yours** (e.g. `America/New_York`). AAP does not assume your local time: with
     the wrong zone, "midnight" runs at another hour.
   - Repeat: **Daily**, every 1 day. No end. Save.

The nightly email comes only when a host was changed or failed (an empty night sends nothing);
`esxi_security_email_only_if_changed: false` emails every night.

### A host that needs SSH (a support case)

The nightly run would turn SSH off again. Exempt the host while the case is open, in the
template's Variables:

```yaml
esxi_security_exclude_hosts: [esx07.yoursite.mil]
```

Then turn SSH on in the vSphere Client (and lockdown off if the vendor needs the Host Client).
Remove the line when the case is closed: the next night sets the host back. To **undo** on
purpose for every host: `esxi_security_lockdown: disabled`, and `esxi_security_ssh: ""` to leave
SSH as it is.

| Setting | Default | What it does |
|---|---|---|
| `esxi_security_hosts` | `[]` (all) | only these hosts (names, `*` and `?` allowed; the short name works) |
| `esxi_security_clusters` | `[]` (all) | only the hosts of these clusters |
| `esxi_security_exclude_hosts` | `[]` | never these hosts |
| `vmware_datacenter` | (all) | one datacenter only |

## The ESXi network check: vmkping, vMotion, MTU, storage latency

*ESXi - network check* (`playbooks/esxi_network_check.yml`) answers "would vMotion work between these hosts, at full
speed?" without moving a VM. Read-only, nothing is changed on the hosts, SSH stays off: each ping is esxcli's `network
diag ping` (the same as `vmkping` on the host), run on the host through vCenter - as `govc host.esxcli` and PowerCLI's
`Get-EsxCli` do. No survey; schedule it weekly, or run it after a network change.

What it does, per vCenter:

1. **Every host's VMkernel adapters** - address, MTU, network stack, the services on each (vMotion, vSAN, management...)
   and the MTU of its switch (standard or distributed).
2. **vmkping between the hosts of each cluster**, on each adapter with vMotion (`vm_hostnet_services`): from every host
   to every other host, the adapter's full size with "don't fragment" - 8972 bytes on an MTU of 9000 - so jumbo frames
   are proven end to end. When that fails, a small ping too: small passes, big fails = an MTU smaller on the way (a
   switch port, an uplink, a router); both fail = no path at all (address, VLAN, port group, gateway).
3. **Pings to your targets** (`vm_hostnet_targets`) from every host - an NFS or iSCSI array, a gateway.
4. **The storage latency** each host sees on each datastore, from the hosts' real-time statistics (the last hour).

The report puts the problems first - one line per cause: a host whose path drops jumbo frames is one line, not one per
ping; a datastore slow from every host is one line (the array), from one host that host (its paths) - then the
adapters, every ping (status, bytes, answered, average and highest round trip) and the latency, the worst first.

| Status | When |
|---|---|
| critical | full-size pings fail while small ones pass (an MTU on the way); no answer at all; a round trip from 150 ms (`vm_hostnet_rtt_crit_ms`, vMotion's limit); a datastore's average latency from 50 ms (`vm_hostnet_latency_crit_ms`) |
| warning | some pings lost; a round trip from 5 ms (`vm_hostnet_rtt_warn_ms`); latency from 20 ms (`vm_hostnet_latency_warn_ms`); the hosts of a cluster on different MTUs; an adapter's MTU above its switch's; a host without vMotion while the others have it, or a cluster with none; a ping that could not run |

### Set up the network check

1. **The privilege.** The vCenter account needs **Host > CIM > CIM interaction** on the hosts, for the pings (step 2
   of "Before you start"). Read-only reads the rest.
2. **The template.** *ESXi - network check*, playbook `playbooks/esxi_network_check.yml`, the VMware vCenter credential,
   the execution environment of your other VMware jobs, no Limit. `report_email_to` on its Variables to email it.
3. **The first run** with `vm_hostnet_raw: true` on its Variables (or at launch): the job prints the first ping, and the
   first one that failed, whole - the host's ESXi version, its own parameters of `esxcli network diag ping`, what was
   sent, the request and the answer or the fault as the host sent it. If the round trips in the report look a
   thousand times off, or a host says `could not ping: InvalidArgument` (it refused a parameter of the ping), send
   that output - ESXi versions name the fields and the parameters differently. Then take the setting off.
4. Optional: `vm_hostnet_targets`, e.g. `[{name: NFS array, host: 192.0.2.50, interface: vmk2}]` (`interface` - the
   adapter to ping from; default the management one); `vm_hostnet_services: [vmotion, vsan]` for vSAN's network too.

| Setting | Default | |
|---|---|---|
| `vm_hostnet_services` | `[vmotion]` | the adapters' services pinged between the hosts of a cluster: `vsan`, `management`, `vSphereProvisioning`... |
| `vm_hostnet_targets` | `[]` | pinged from every host |
| `vm_hostnet_hosts` / `_clusters` / `_exclude` | `[]` | only these hosts / clusters, never these (names, `*` and `?`) |
| `vm_hostnet_ping` | `true` | `false` = the adapters and the latency only |
| `vm_hostnet_ping_count` | `3` | pings per pair |
| `vm_hostnet_max_pairs` | `400` | pings at most per vCenter: a cluster of n hosts makes n x (n-1) - 16 hosts, 240 |
| `vm_hostnet_workers` | `4` | pings at the same time |
| `vm_hostnet_rtt_warn_ms` / `_crit_ms` | `5` / `150` | round trip |
| `vm_hostnet_latency` | `true` | read the storage latency |
| `vm_hostnet_latency_warn_ms` / `_crit_ms` | `20` / `50` | a datastore's average read or write latency |
| `vm_hostnet_raw` | `false` | print the first ping, and the first one that failed, whole: the host's parameters of the command, what was sent, the request, the answer or the fault |
| `vm_hostnet_fail` | `false` | `true` = the job shows failed on a warning or worse, for workflows |

Each ping is sent the way the host's own esxcli describes the command: its parameter list is read once per host (as
govc and PowerCLI do), the arguments go in the host's order and only the ones it knows - a parameter the host does not
have (`df` on an old host) is left out and the ping's note says so. The adapters table shows each host's ESXi version
and build, so hosts that answer differently show their version next to their adapters.

A host in maintenance mode or not connected is listed under "Hosts not checked" and not pinged from or to. A cluster is
its datacenter's: when two datacenters both have a *Production*, they are two clusters - the hosts of one are never
pinged from the other's, and the report names them `DC1/Production` and `DC2/Production`. The result is also the job
artifact `esxi_network` (the counts and every ping).

## Certificates of vCenter and the ESXi hosts: incidents and CSRs (weekly)

With `cert_renew_servicenow: catalog` there is no incident: each CSR is ordered from your PKI's catalog item,
and that request is the CSR's record (no second CSR while it is open): [CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md).

Two jobs, with the same settings:

| Template | Playbook | Credentials | What it does |
|---|---|---|---|
| `VMware - certificate report` | `playbooks/vmware_cert_report.yml` | VMware vCenter | **the report only**: every certificate, soonest expiry first, and for each one due what the renewal would do. Never ServiceNow, never a CSR - even with the ServiceNow credential attached. Printed and emailed |
| `VMware - certificate renewal` | `playbooks/vmware_cert_renew.yml` | VMware vCenter, ServiceNow API | the same report, **and** an incident and a CSR for each certificate due (below) |

**The expiry timeline** (1.64.0, the report template): what expires next, above the report's tables. It changes no
incident, no CSR and no status. `cert_timeline: false` leaves it out.

- **The website** (atlas and brief looks): the next `cert_timeline_days` (120) on one axis. Rows: *vCenter*, then a row
  per cluster, and *ESXi hosts* for a host in no cluster. Hover a mark for the certificate, its issuer, its expiry date
  and who renews it.
- **The email**: three boxes and the table *Certificates to renew, soonest first*. The workbook
  (`report_email_xlsx: true`) gets a *Timeline* sheet.
- **The bands**: critical from `vmware_cert_crit_days` (7), warning from `vmware_cert_warn_days` (30), Low up to twice
  the warning days (60 or more).
- **Renewed by**: *VMware - certificate renewal (a CSR)*. A VMCA certificate: *by hand in vCenter*, unless
  `vmware_cert_vmca_csr: true`.
- How to read it: [RUNBOOKS.md](RUNBOOKS.md#certificate-report-playbookscert_reportyml).

**No inventory of hosts.** Both run on the AAP side and talk to vCenter only: each host's certificate is
read through vCenter, and its CSR is made through vCenter's API - no SSH, no ESXi account. vCenter's own
certificate is read on its address, port 443. The template needs an inventory picked (any one); leave
**Limit** empty - pick hosts with `vmware_cert_only`.

The renewal, `playbooks/vmware_cert_renew.yml` (template `VMware - certificate renewal`):

1. It reads **vCenter's certificate** - its Machine SSL certificate, the one its web pages show -
   and the certificate of **every ESXi host** connected to it (`vmware_cert_esxi: false`: vCenter's
   only). Reading changes nothing.
2. Each certificate that expires within **`vmware_cert_warn_days`** (30) - or has expired - is
   **due**, and gets a **ServiceNow incident**: critical within `vmware_cert_crit_days` (7), else
   warning, whatever `servicenow_min_severity` says.
3. For each due certificate, a **CSR** (certificate signing request) is made **where its key
   stays** and attached to the incident, with a work note: the certificate, the names in the CSR,
   and what to do next.
   - **vCenter** makes its own, through its API - the same as the vSphere Client's *Generate
     Certificate Signing Request*. The subject and names are the current certificate's. The new
     key stays in vCenter's certificate store.
   - **An ESXi host** makes its own - the same as the vSphere Client's *Generate CSR using FQDN*.
     The new key stays on the host.
4. While a certificate is due, each run adds a note to its incident. Once it is renewed, the next
   run notes the incident as cleared (`servicenow_resolve_cleared: true` resolves it).

**Nothing in use is changed.** A CSR only makes a new key that waits: vCenter and the hosts keep
their certificates, no service restarts. Installing the issued certificate is a later step, by a person,
as the work note says (that step does restart vCenter's services before 8.0 Update 2; a host may need a
reconnect). It is emailed (`report_email_to`), and a dry run (Check) makes no CSR and sends nothing.

**One incident per certificate.** 15 hosts due: 15 incidents, each with its own CSR and steps, all for
`servicenow_assignment_group`. A run again adds a work note to the same incident - never a second
incident or a second CSR for the same certificate. A renewed certificate's incident is noted as cleared
(resolved with `servicenow_resolve_cleared: true`); when it comes due again years later, that is a new incident.

| The certificate | Incident | CSR | The work note says (step 3) |
|---|---|---|---|
| vCenter's, signed by your PKI (or self-signed) | yes | made by vCenter | Administration > Certificate Management > Machine SSL Certificate > Import and Replace Certificate > *Replace with external CA certificate where CSR is generated from vCenter Server (private key embedded)*: the issued certificate, and the CA chain. A snapshot first; vCenter HA off |
| An ESXi host's, signed by your PKI (or self-signed) | yes | made by the host | ESXi 8.0 Update 3 and later: the CA chain in vCenter's Trusted Root Certificates, `vpxd.certmgmt.mode` = `custom`, then the host > Configure > System > Certificate > Manage with External CA > Import and Replace > *Replace with external CA certificate where CSR is generated by ESXi (Private key embedded)* |
| Signed by vCenter's own CA (VMCA - how vCenter gives hosts their certificates unless told otherwise) | yes: it says to renew it in vCenter (its **Renew**) | none (`vmware_cert_vmca_csr: true`: one, to replace it with a certificate of your PKI) | - |

**One CSR per renewal.** vCenter and each host keep **one** waiting key: a second CSR replaces it,
and the certificate the PKI issues for the first one no longer fits. So the job makes a CSR once.
Before it makes one, it looks at the certificate's incident: a CSR attached, or in a work note (when
ServiceNow refused the attachment) - and then it makes none. For the same reason, **make no CSR in
the vSphere Client** while the PKI signs this one. A CSR lost? Close the incident: the next run
opens a new one, with a new CSR. Without the ServiceNow credential nothing would record the CSR, so
none is made (`vmware_cert_csr_without_servicenow: true` makes them and prints them).

### Try it on certificates that are years from expiring

Every certificate you have is far from expiring, and you cannot add one that is not. Raise
`vmware_cert_warn_days` for a run: with `200`, every certificate that expires within 200 days is
due (`3650`: within 10 years). It is one number for both: the report's amber, and the renewal's incident
and CSR. Each incident says the number it was opened with (`Due: it expires within
vmware_cert_warn_days (200 days)`).

0. **The report of every host:** the `VMware - certificate report` template with
   `vmware_cert_warn_days: 200` - every certificate, and what the renewal would do for each one due.
   Nothing is sent anywhere but the email.
1. **Dry run.** Launch with Job type **Check** and these Variables:

   ```yaml
   vmware_cert_warn_days: 200
   vmware_cert_only: [esx01.yoursite.mil]       # one host; e.g. [esx01, esx02] or ["esx0*"]; your vCenter by its name
   ```

   The output says what it would do: `would open: esx01.yoursite.mil: ESXi host certificate ...`
   and `would make the CSR, and would open a ticket and attach it`.
2. **The incident only.** The same Variables plus `vmware_cert_make_csr: false`, Job type **Run**.
   One incident, for that host.
3. **With the CSR.** Remove `vmware_cert_make_csr: false` and run again. The host makes the CSR; it
   is attached to the same incident with the work note. Run it once more: no second CSR (`CSR on
   the ticket already`). Pick a host whose certificate is not being renewed right now: its CSR
   replaces any CSR the host already had waiting.
4. **vCenter.** The same with `vmware_cert_only: [vc01.yoursite.mil]`. vCenter's CSR needs the
   account's certificate rights ("Before you start", step 2). One vCenter first.
5. **Clean up.** Run without those lines (back to 30 days) and with
   `servicenow_resolve_cleared: true`: the test incidents are noted and resolved. Leave none open -
   an open test incident would be used again when that certificate really comes due.

### Set it up

1. **The vCenter account**: the certificate rows in "Before you start", step 2.
2. **Templates > Create template > Create job template** - the report first:
   - Name: `VMware - certificate report`. Playbook: `playbooks/vmware_cert_report.yml`. Inventory: any.
     Execution environment: your VMware one. Credentials: your **VMware vCenter** credential only
   - Variables: `report_email_to: vmteam@yoursite.mil`. Tick **Prompt on launch** next to **Variables**. Save.
   - Schedule it weekly if you like (Monday 07:00): the list to hand to whoever renews certificates.

   Then the renewal - **Create job template** again:
   - Name: `VMware - certificate renewal`
   - Inventory: any (e.g. your VMware one). Project: site-automation. Playbook: `playbooks/vmware_cert_renew.yml`
   - Execution environment: your VMware one. Credentials: your **VMware vCenter** credential and
     your **ServiceNow API** credential
   - Tick **Prompt on launch** next to **Job type** and next to **Variables** (to try it)
   - Variables: `servicenow_assignment_group: YOUR GROUP NAME` (who gets the incidents) and
     `report_email_to: vmteam@yoursite.mil` - the rest: [aap/extra_vars/vmware_cert_renew.yml](../aap/extra_vars/vmware_cert_renew.yml)
   - Save.
   - Optional - the days asked at launch instead of typed into Variables: the template's **Survey**
     tab > **Create question**, three times, then switch the survey **on**:

     | Question | Answer variable name | Answer type | Default | Required |
     |---|---|---|---|---|
     | Days to expiry (raise it to try the job) | `vmware_cert_warn_days` | Integer | `30` | yes |
     | Only these vCenters or hosts (empty = all) | `vmware_cert_only` | Text | (empty) | no |
     | Make the CSRs | `vmware_cert_make_csr` | Multiple choice (single select): `true`, `false` | `true` | yes |

     A schedule runs with the defaults (30, all, true).
3. **Try it**, as above.
4. **Every week:** the template's **Schedules** tab > **Create schedule**, e.g. every Monday at
   07:00 in your time zone. 30 days gives four runs before a certificate expires; the incident is
   open from the first.

| Setting | Default | What it does |
|---|---|---|
| `vmware_cert_warn_days` | `30` | a certificate that expires within this many days is due. Raise it to try the job |
| `vmware_cert_crit_days` | `7` | within this many days (or expired) the incident is critical |
| `vmware_cert_only` | `[]` (all) | only these vCenters and hosts (names, `*` and `?` allowed; the short name works) |
| `vmware_cert_make_csr` | `true` | `false` = the incidents only |
| `vmware_cert_esxi` | `true` | `false` = vCenter's certificate only |
| `vmware_cert_vmca_csr` | `false` | `true` = a CSR also for a certificate signed by VMCA |
| `vmware_cert_vmca_issuers` | `[]` | more issuers to take as VMCA (`*` and `?` allowed) |
| `vmware_cert_csr_fields` | `{}` | subject fields for vCenter's CSR (`organization`, `organization_unit`, `locality`, `state_or_province`, `country`, `key_size`) over the current certificate's |
| `vmware_cert_csr_without_servicenow` | `false` | `true` = make the CSRs without the ServiceNow credential, and print them |

The attachment's name and type are the Linux renewal's settings: `cert_renew_attach_ext` (`csr`;
`txt` for an instance that refuses `.csr`) and `cert_renew_attach_retry_txt`.

### Whoever gets the incident

1. Submit the attached CSR to the PKI for a server certificate (the same names).
2. Attach the issued certificate (Base64 `.cer` / `.crt`) and its chain to the incident.
3. Install it as the work note says. The next run reads the new certificate and notes the incident
   as cleared.

With the CSRs ordered from the catalog instead (`cert_renew_servicenow: catalog`), the install can be the
automation's, after an approval: [Installing the issued certificates](#installing-the-issued-certificates-of-vcenter-and-the-esxi-hosts-with-an-approval).

## Installing the issued certificates of vCenter and the ESXi hosts (with an approval)

With the CSRs ordered from your PKI's catalog item (`cert_renew_servicenow: catalog`,
[CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md)), the PKI puts the issued certificate on the request (RITM), and
two jobs with an approval between them put it in place - no file to copy, no `rui.crt` / `rui.key` to name, no key to
handle: the key was made by vCenter or the host with its CSR and never left it.

*VMware - certificate request* (on demand) makes the CSR on the host you name and orders it: `RITM0012345`. The PKI
puts the issued certificate on that request. Then the workflow, with that number:

```workflow
[VMware - certificate install - check]  the survey asks the RITM; red ("NEEDS APPROVAL") when it is ready
   |  Run on fail
   v
[Approval]  "Install these?"
   |  Run on success
   v
[VMware - certificate install - approved]  installs exactly the approved ones
```

**By hand first, more automation when you want it.** You name the request (the workflow's survey asks the RITM); the
check reads that request alone. Two steps further, each a switch: the weekly renewal orders the CSRs of the
certificates due by itself (`VMware - certificate renewal` with `cert_renew_servicenow: catalog`), and the check looks
up the request of every certificate without being told (`vmware_cert_install_search: true`, a schedule on the
workflow) - then only the approval is left to a person.

### Certificate target pick lists

1. Run **AAP - set up job templates** to add the VMware certificate surveys and install workflow.
2. On **VM - refresh the pick lists**, attach **VMware vCenter** and **Red Hat Ansible Automation Platform**. The AAP account needs the **Admin** role on the survey targets. Give the refresh job the same vCenter scope as the certificate jobs.
3. Run the refresh to populate **VMware - certificate request**. To refresh the directory install surveys too, add the following variable. You can schedule the same job for periodic updates.

   ```yaml
   vm_pick_cert_install_templates: ["VMware - certificate install - check", "vCenter and ESXi certificate install, with an approval"]
   ```

The refresh upgrades the old text questions and fills the multi-select list from vCenter. Entries read
`vc01.corp.example.mil / Cluster A / esx01.corp.example.mil (expires 2027-01-31)` and omit expiry when unknown.
An empty list shows a message to run the refresh. The jobs resolve each pick against live inventory.
Existing callers can still pass exact host names as a YAML list or a delimited string in
`vmware_cert_request_for` and `vmware_cert_install_for`.

For directory installs, pick the targets on the workflow survey. The check verifies them and passes
the plan to approval. The approved step takes its targets from that plan. For ServiceNow installs,
give the RITM and leave the directory host picker empty.

### Request a certificate now

For on-demand host maintenance and node windows, see [Operations actions](OPS_ACTIONS.md).

*VMware - certificate request* (`playbooks/vmware_cert_request.yml`): targeted, on-demand CSR generation for the vCenters and ESXi hosts named in `vmware_cert_request_for` (exact names, no `*` or `?`, no Limit; accepts a YAML list or comma/newline-separated survey string).

1. **Force regardless of expiry (`vmware_cert_request_force: true`, default):** every named target receives a CSR regardless of days left, marked `forced - N days left` in the report. A certificate with an existing pending request/CSR still never gets a second CSR (`SA-VMCERT-19`) unless `vmware_cert_request_replace_pending: true`.
   > **Warning — key-replacement risk:** On an ESXi host or vCenter, generating a new CSR **overwrites the single pending private key** waiting on that host. Any earlier in-flight CSR or certificate issued for the old CSR will no longer match the host's key. Set `vmware_cert_request_replace_pending: true` only when intentionally abandoning the previous pending request.
2. **Maintenance mode before CSR (`vmware_cert_request_maintenance`, default `false` since 1.153.0):** when `true`, before making the CSR on an ESXi host, the job enters maintenance mode (vSAN-aware via `vmware_cert_maintenance_vsan_mode: ensureObjectAccessibility`, timeout `vmware_cert_maintenance_timeout: 1800`). It **never powers off any VM**; if the host has running non-vCLS VMs that cannot move (standalone host, DRS not `fullyAutomated`, no other healthy cluster host, or insufficient free cluster memory), it refuses with `SA-VMCERT-05`. The host stays in maintenance mode for the install job unless `vmware_cert_request_exit_maintenance: true`.
3. **CSR generated on the host:** the private key stays on the ESXi host or vCenter. By default, `vmware_cert_request_san: [fqdn, short, ip]` requires the full and short DNS names and the management IPv4 address, plus IPv6 addresses when configured. ESXi uses its dotted inventory name or configured host and domain name, and the VMkernel adapters tagged for Management (or `vmk0` if none are tagged). Before generating an ESXi CSR (request and renewal), `vmware_cert_fix_host_domain: true` (default, also asked by the survey question *Fix a missing ESXi DNS domain before the CSR?*) checks `dnsConfig`: if `domainName` is empty (or `hostName` differs only in case) and the host's vCenter name is an FQDN whose first label matches `hostName` (case-insensitive), the job sets `hostName` (lower-case label) and `domainName` (the rest of the vCenter name) via vCenter's `HostNetworkSystem.UpdateDnsConfig` API (no SSH), re-reads the host, prints `set DNS domain on <host>: <domain>` (`would set` in Check mode), and then makes the CSR. Hosts using DHCP DNS (`dnsConfig.dhcp: true`) or whose names do not line up are left unchanged with `INFO SA-VMCERT-24` and the `esxcli system hostname set` command. vCenter reads its appliance hostname and management interface (`nic0`) through the appliance API and adds those names to the current certificate's SANs and common name. The vCenter credential needs read access to those appliance networking endpoints. The job checks the returned CSR before delivery. A host whose CSR lacks required SANs is skipped for delivery and fails the job with `SA-VMCERT-23` after processing the other hosts.
   The DNS domain fix needs the vCenter privilege `Host.Config.Network` (Host > Configuration > Network configuration) on the hosts; without it the job prints `INFO SA-VMCERT-24` and the `esxcli` command instead.
4. **Selectable outputs (at least one must be enabled, else `SA-VMCERT-02`):**
   - **ServiceNow catalog (`vmware_cert_request_servicenow: true`, default):** orders the DoD PKI catalog item and attaches the CSR, printing `ORDERED RITM...`. The RITM work note lists the CSR's SANs. ([CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md)).
   - **Email (`vmware_cert_request_email: [...]`):** emails the `.csr` file(s) and a summary table (host, subject, SANs, key size, CSR SHA-256, public-key SHA-256, RITM, directory) via `site_email`.
   - **Directory / SMB share (`vmware_cert_request_dir: ...`):** writes `<dir>/<host>/<host>.csr` and `<dir>/<host>/request.json` (`host`, `vcenter`, `kind`, `csr_file`, `csr_sha256`, `public_key_sha256`, `subject`, `key`, `sans`, `old_cert_expires`, `old_cert_sha256`, `date`, `ritm`, `aap_job_id`). Supports a persistent filesystem mount on the AAP execution node and a Windows file share UNC (`\\fileserver.yourdomain.mil\share\folder`) over SMB using the **Windows file share** credential (`SMB_SHARE_USERNAME` / `SMB_SHARE_PASSWORD`, no OS mount needed).

Check mode (`--check`) shows the planned SANs in the recap without generating a CSR, changing maintenance mode, or sending or writing outputs.

### Upgrade the install workflow survey from 1.148.4

In AAP, open **Templates → vCenter and ESXi certificate install, with an approval → Survey**. Keep the existing site questions. Edit the existing Text question with variable `vmware_cert_install_ritm`, clear **Required**, and clear any saved default RITM. Add any missing questions from this table, then save and enable the survey.

| Question | Variable | Type | Choices or default |
| --- | --- | --- | --- |
| Certificate source | `vmware_cert_install_source` | Multiple Choice (single select) | `servicenow`, `directory`; default `servicenow` |
| Request number | `vmware_cert_install_ritm` | Text | Blank |
| vCenter or ESXi hosts for directory install | `vmware_cert_install_for` | Multiple Choice (multi-select) | Choices from the refresh job |
| Certificate directory or SMB share | `vmware_cert_install_dir` | Text | Blank |
| Exit maintenance mode after install? | `vmware_cert_install_exit_maintenance` | Multiple Choice (single select) | `true`, `false`; default `true` |

### Shared pending requests and directory access

**VMware - certificate request** keeps its pending CSR records in `vmware_cert_pending_dir` (an SMB folder or persistent mount). It defaults to the request (or install) share; set it at inventory level for email-only or ServiceNow-only runs. **VMware - certificate renewal** is unchanged and does not use it. Create the folder first on SMB and attach **Windows file share** to both jobs. For filesystem paths, expose the same persistent storage to every execution node. Job-local paths (including `/tmp` and `/runner`) and paths whose mount is missing are refused. Apply the same storage rules to the directory output and expose it to install jobs.

List previous directory outputs in `vmware_cert_pending_legacy_dirs` during migration. Keep the ServiceNow credential attached when checking existing requests there. Reconcile requests sent by email before this shared record was configured before enabling CSR generation. The shared store holds CSRs and delivery receipts and records a reservation before VMware can generate a key. A job that terminates abruptly can leave a `lock` directory. Confirm the job has stopped and reconcile its pending CSR before removing the lock. A reservation without a verified CSR requires recovery or `vmware_cert_request_replace_pending: true`.

Grant the vCenter credential `Host.Config.Maintenance` on each ESXi host whose maintenance state the job may change. The check verifies the privilege on the target host before entering or exiting maintenance.

### Step-by-step: Request -> PKI -> Install (both sources)

1. **Request CSR(s):** Launch **VMware - certificate request** (test with **Check** first) naming your ESXi host(s) in `vmware_cert_request_for`, choosing your output(s):
   - *ServiceNow flow:* keep `vmware_cert_request_servicenow: true` (note the printed `RITM0012345`).
   - *Directory / offline PKI flow:* set `vmware_cert_request_dir` (e.g. `\\fileserver.yourdomain.mil\pki\esxi` with the **Windows file share** credential, or a path on AAP) and optionally `vmware_cert_request_email: [pki-ops@yoursite.mil]`; set `vmware_cert_request_servicenow: false` if ServiceNow is not used.
   The host enters maintenance mode and stays in maintenance mode while awaiting the certificate.
2. **Submit to DoD PKI & stage issued certificate:**
   - *ServiceNow source:* the PKI attaches the issued `.cer`/`.p7b` to the `RITM` (or its `SCTASK`).
   - *Directory source:* place the issued certificate (`.cer`, `.crt`, `.pem`, `.p7b`, DER or PEM; chain files allowed) into `<vmware_cert_install_dir>/<host>/`. Keep your DoD CA bundle in `cert_install_ca_bundle` (`playbooks/files/dod_pki_bundle.p7b`).
3. **Verify & approve (Install Check):** Launch workflow **vCenter and ESXi certificate install, with an approval**:
   - *ServiceNow source:* `vmware_cert_install_source: servicenow`, `vmware_cert_install_ritm: RITM0012345`.
   - *Directory source:* `vmware_cert_install_source: directory`, `vmware_cert_install_dir: ...`, `vmware_cert_install_for: [esx01.yoursite.mil]`.
   The check reads vCenter + the issued cert, verifies public-key match against the CSR (`SA-VMCERT-12`), SAN/CN match (`SA-VMCERT-13`), validity (`SA-VMCERT-14`), DoD CA chain (`SA-VMCERT-15`), and `vpxd.certmgmt.mode = custom` (`SA-VMCERT-16`), and stops at the approval gate (`NEEDS APPROVAL`).
4. **Install & verify (Approved):** Approve the workflow gate. **VMware - certificate install - approved** re-runs all pre-install verifications, adds missing CA roots to vCenter, installs the cert (`InstallServerCertificate`), waits for vCenter (`vmware_cert_install_host_wait`), performs a direct TLS handshake on port `vmware_cert_install_host_port` (`443`) to confirm the served SHA-256 fingerprint (`SA-VMCERT-17`), and exits maintenance mode (`vmware_cert_install_exit_maintenance: true`) only if the host is connected and healthy (`SA-VMCERT-07`).

### Assign by team or deliver a bulk ZIP

To enable **Assign the request to (team)**, set `cert_request_teams` and `cert_request_team_hosts` in inventory
and run **AAP - set up job templates**. Each selected team with new CSRs gets one ServiceNow
request by default. Unmatched hosts go to the first selected team. With no selection, all new
CSRs share one request. The job attaches each CSR individually and records the hosts and PEMs in one work note.
For multiple CSRs it also attaches a ZIP with a manifest for PKI staff.
Choose **No** for **One ServiceNow request for this run?** to order per CSR.

Enable **Bundle the CSRs into one zip (for the PKI site's bulk upload)** for share or email delivery.
The share or directory gets `<prefix>-csr-bundle-YYYYmmdd-HHMM.zip` at its root. The prefix is
`vmware` for a CLI run and includes the job ID in AAP. Email recipients receiving all the individual
CSRs also get the ZIP. If that email fails, the job retries once with the individual files. See
[certificate request setup and troubleshooting](CERT_RENEWAL_CATALOG.md#team-assignment-bulk-upload-and-csr-work-notes).

### The check (reads only)

1. **Source selection (`vmware_cert_install_source`):**
   - `servicenow` (default): reads the request named in `vmware_cert_install_ritm` (or all requests when `vmware_cert_install_search: true`).
   - `directory`: reads `<vmware_cert_install_dir>/<host>/` for hosts listed in `vmware_cert_install_for` (or all matching subdirectories when `vmware_cert_install_search: true`), matching `.cer`/`.crt`/`.pem`/`.p7b` (DER, PEM, PKCS7, zip) against `request.json` and/or `<host>.csr`.
2. **Pre-install verification (refuses with coded error and exact diff if anything fails):**
   - **Public key (`SA-VMCERT-12`):** certificate SPKI SHA-256 must match the CSR's `public_key_sha256`.
   - **SANs / CN (`SA-VMCERT-13`):** `vmware_cert_install_verify_name: true` verifies the host's name is in the certificate's SANs (or CN if no SANs) and no expected SANs were dropped (unless `cert_install_fewer_names: true`).
   - **Validity (`SA-VMCERT-14`):** not expired, not before valid-from, and at least `cert_install_min_days` remaining.
   - **DoD CA chain (`SA-VMCERT-15`):** chain must be valid, non-expired, and anchored to `cert_install_ca_bundle` or to trust already configured in vCenter. Directory-supplied CA certificates can complete the chain to one of these anchors.
3. **What installing it would do**, read from vCenter:
   - **An ESXi host:** must be connected, and **vCenter's `vpxd.certmgmt.mode` must be `custom`** (`SA-VMCERT-16`). When `vmware_cert_install_tls_verify: true`, plans the post-install TLS handshake check; when the host is in maintenance mode and `vmware_cert_install_exit_maintenance: true`, plans exiting maintenance mode after verification. A retry with the exact installed fingerprint verifies TLS and completes any outstanding maintenance exit without replacing the certificate.
   - **vCenter's own (Machine SSL) certificate:** checks whether services restart (**before vCenter 8.0 Update 2 they do, about 10 to 20 minutes without vCenter**).
4. **Ready ones go to the approval:** the job lists them and ends red - `NEEDS APPROVAL: ...` - so the workflow takes its *Run on fail* path. Nothing ready: it stays green.

```
READY | esx01.yoursite.mil | ESXi host | RITM0012345 | add the CA chain to vCenter vc01.yoursite.mil's trusted roots (CN=DOD ID CA-70,...) ; install it on the host (InstallServerCertificate: the key the host made with its CSR) and tell the host's services ; reconnect the host in vCenter vc01.yoursite.mil if it shows disconnected; then vCenter vc01.yoursite.mil must show the new certificate ; re-read the ESXi host's served TLS certificate on port 443 and confirm its SHA-256 fingerprint | the new one: serial 4A3F..., expires 2027-12-05 14:02 UTC (from esx01.cer) | the host stays in use: no maintenance mode, its VMs keep running
READY | vc01.yoursite.mil | vCenter Machine SSL | RITM0012346 | replace vCenter vc01.yoursite.mil's Machine SSL certificate (the key vCenter made with its CSR) and add the CA chain ; then port 443 must serve it | ... | vCenter 7.0.3 (24322831): its services RESTART - about 10 to 20 minutes without vCenter ...
WAITING | esx02.yoursite.mil | ESXi host | RITM0012347 | RITM0012347 (Work in Progress): no certificate for this key on it yet
HELD | esx03.yoursite.mil | ESXi host | RITM0012348 | vCenter vc01.yoursite.mil's vpxd.certmgmt.mode is vmca, not custom: ...
```

### The approved install (after the approval)

It takes only the plan of **its own workflow's** check step (`vmware_cert_install_plan_workflow`), and re-runs every verification (key, SAN/CN, expiry, chain, mode, connection) before touching the host:

- **ESXi hosts, one by one:** adds missing CA chain to vCenter's trusted roots; installs the certificate (`InstallServerCertificate` - the host's waiting key); notifies affected services; waits until vCenter shows the new certificate (`vmware_cert_install_host_wait`, 300 s, reconnecting if needed); **re-reads the served certificate via TLS handshake** on port `vmware_cert_install_host_port` (`443`) to confirm its SHA-256 fingerprint (`SA-VMCERT-17`); and **exits maintenance mode** (`vmware_cert_install_exit_maintenance: true`) only if the host is connected and healthy (`SA-VMCERT-07`).
- **vCenter's own**, last: replaces its Machine SSL certificate and verifies port 443 (`vmware_cert_install_vcenter_wait`, 1800 s).
- A **work note** on each ServiceNow request (when `ritm_sys_id` is present).
- Check mode (`--check`) says `WOULD INSTALL` and changes nothing.

### Troubleshooting (`SA-VMCERT-xx`)

| Code | Meaning | One-line fix |
|---|---|---|
| `SA-VMCERT-01` | Invalid/missing target host list or Limit excluding `localhost` | Set `vmware_cert_request_for` / `vmware_cert_install_for` to exact names (no wildcards) and clear any Limit |
| `SA-VMCERT-02` | No CSR output enabled | Enable at least one of `vmware_cert_request_servicenow`, `vmware_cert_request_email`, or `vmware_cert_request_dir` |
| `SA-VMCERT-03` | Missing ServiceNow API credential or wrong `cert_renew_servicenow` | Attach **ServiceNow API** credential (or set `vmware_cert_request_servicenow: false`) |
| `SA-VMCERT-04` | Host not found in vCenter or not connected | Verify exact host name, `vmware_vcenters`, and host connection state |
| `SA-VMCERT-05` | Host has running VMs that cannot move (never powers VMs off) | Enable fully automated DRS with capacity on another host or vMotion VMs off manually |
| `SA-VMCERT-06` | Entering maintenance mode failed or timed out | Check running VMs, vSAN health, or raise `vmware_cert_maintenance_timeout` |
| `SA-VMCERT-07` | Exiting maintenance mode refused (host unhealthy/red/quarantine) | Inspect host in vCenter and exit maintenance mode manually once healthy |
| `SA-VMCERT-08` | CSR generation failed on ESXi/vCenter | Verify vCenter privileges (`CertificateManagement` / `Host certificate`) and retry |
| `SA-VMCERT-09` | Directory or SMB share error | Verify path/`\\server\share\folder`, **Windows file share** credential (`user@YOURDOMAIN.MIL`), `smbprotocol`, and Modify ACLs. If you see `digital envelope routines` / `unsupported` — FIPS blocked NTLM: use the server's FQDN in the path (not a short name) and user@REALM (capitals) in the Windows file share credential; keep auth negotiate |
| `SA-VMCERT-10` | CSR email failed or SMTP settings missing | Set `report_email_smtp_host` and `report_email_from` (and SMTP relay credential if needed) in `all.yml` |
| `SA-VMCERT-11` | Issued certificate not found/unreadable in `<dir>/<host>/` | Place the PKI `.cer`/`.crt`/`.pem`/`.p7b` in `<dir>/<host>/` and re-run check |
| `SA-VMCERT-12` | Public key mismatch between issued cert and CSR | Ensure issued cert is for this host's pending CSR; re-request if key was overwritten |
| `SA-VMCERT-13` | Subject CN / SAN mismatch or missing expected SAN | Re-issue cert with exact host FQDN/IP in SAN and CN (or `cert_install_fewer_names: true`) |
| `SA-VMCERT-14` | Certificate expired, not valid yet, or `< cert_install_min_days` | Obtain a valid certificate with sufficient remaining days from the PKI |
| `SA-VMCERT-15` | Missing, incomplete, expired, or untrusted CA chain | Provide complete `.p7b` chain and set `cert_install_ca_bundle` to the DoD PKI bundle |
| `SA-VMCERT-16` | `vpxd.certmgmt.mode` not `custom` or host cert changed since request | Set `vpxd.certmgmt.mode = custom` in vCenter and re-run check |
| `SA-VMCERT-17` | Install failed or served TLS SHA-256 mismatch | Check `hostd`/`rhttpproxy`, port 443 reachability, or raise `vmware_cert_install_host_wait` |
| `SA-VMCERT-18` | Invalid install source or missing RITM/dir/host target | Set `vmware_cert_install_source` (`servicenow` or `directory`) and target inputs |
| `SA-VMCERT-19` | Pending CSR/request already exists | Install the existing request/CSR or set `vmware_cert_request_replace_pending: true` |
| `SA-VMCERT-20` | Target resolves to multiple inventory objects, or (ESXi CSR over SSH) one host name picked under two vCenters | Use an unambiguous FQDN or narrow `vmware_vcenters`; pick each host name once and run again for the other vCenter. |
| `SA-VMCERT-21` | Shared pending store missing or CSR path lacks a persistent mount | Configure `vmware_cert_pending_dir` and use SMB or expose the same persistent mount to the execution nodes. |
| `SA-VMCERT-23` | The CSR lacks a required DNS or IP SAN, or VMware has no configured value for a required name | Check the SANs in the recap and the host's DNS and management settings. Upgrade vSphere and the execution environment's pyVmomi to versions that support the CSR SAN spec, or set `vmware_cert_request_san` to the SAN types the host provides. |
| `SA-VMCERT-24` | INFO — ESXi DNS domain could not be set automatically (DHCP DNS, name mismatch, or API error) | Run the printed `esxcli system hostname set --host=<host> --domain=<domain>` command on the host (after switching DNS from DHCP if needed), then re-run. |
| `SA-VMCERT-22` | Maintenance privilege missing or could not be verified | Grant `Host.Config.Maintenance` on the target ESXi host. |

### Set it up

1. **The renewal orders from the catalog** (`cert_renew_servicenow: catalog`): [CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md).
   The PKI attaches the issued certificate to the request or its catalog task - with its chain (.p7b), or only the
   .cer when you keep the DoD PKI's CA bundle in your repository (`cert_install_ca_bundle`:
   [CERT_INSTALL.md](CERT_INSTALL.md#when-the-pki-sends-only-the-cer-a-ca-bundle)).
2. **The vCenter account** of the *VMware vCenter* credential: administrator@vsphere.local, or a member of the single
   sign-on group **CAAdmins** - it replaces certificates, reads and adds trusted roots (the certificate rows in "Before
   you start", step 2).
3. **`vpxd.certmgmt.mode` = `custom`** on each vCenter whose hosts get PKI certificates (vCenter > Configure > Settings >
   Advanced Settings). Until then the hosts' certificates are `HELD` (vCenter's own is not).
4. **Two job templates** (inventory: any; execution environment: your VMware one; no Limit):

   | Template | Playbook | Credentials | Options |
   |---|---|---|---|
   | VMware - certificate install - check | `playbooks/vmware_cert_install_check.yml` | VMware vCenter, ServiceNow API | Job type **Check** allowed |
   | VMware - certificate install - approved | `playbooks/vmware_cert_install_approved.yml` | VMware vCenter, ServiceNow API | Variables **not** prompted on launch |

   The settings: [aap/extra_vars/vmware_cert_install_check.yml](../aap/extra_vars/vmware_cert_install_check.yml),
   [aap/extra_vars/vmware_cert_install_approved.yml](../aap/extra_vars/vmware_cert_install_approved.yml).
5. **AAP - set up job templates makes this workflow (1.107.0)**, with the gate between the check and the approval
   (`workflow_gate_var: vmware_cert_install_plan`) and the survey below. By hand: **The workflow** (workflow 39 in [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#39-vcenter-and-esxi-certificate-install-with-an-approval)),
   with a **Survey** (the workflow's Survey tab > Create question, then switch the survey on): question `Request
   (RITM) with the issued certificate`, answer variable name `vmware_cert_install_ritm`, Text, required (not
   required once the search is on: empty = every request). The answer reaches the check; the approved job ignores it.

   | Step | Node | Link |
   |---|---|---|
   | 1 | *VMware - certificate install - check* | (start) |
   | 2 | *Approval* - name `Install the VMware certificates the check listed?`, **Timeout** e.g. 8 hours. Description: `Open the check job: its READY lines say what each one changes - vCenter's own may restart its services.` | **Run on fail**, from 1 |
   | 3 | *VMware - certificate install - approved* | **Run on success**, from 2 |
6. **The request job:** *VMware - certificate request*, playbook `playbooks/vmware_cert_request.yml`, the same
   credentials and execution environment, any inventory, no Limit; a **Survey** question `vCenter or ESXi host
   names (exact)`, answer variable name `vmware_cert_request_for`, Text, required. Tick **Prompt on launch** next to
   **Job type** (to try it as Check).
7. **Try it:** the request job as **Check** for one host (`would make the CSR, and order it`), then for real - its RITM.
   When the PKI has put the certificate on it, the workflow with that RITM: its READY line. The approved job launched
   as **Check** from the workflow says `WOULD INSTALL` and changes nothing.
8. **More automation, later:** `vmware_cert_install_search: true` on the check template, the survey question not
   required, and a daily schedule on the workflow (e.g. 07:30); and the weekly *VMware - certificate renewal* with
   `cert_renew_servicenow: catalog` orders the CSRs of the certificates due by itself.

| Setting | Default | What it does |
|---|---|---|
| `vmware_cert_request_for` | `[]` | the request job: exact vCenter/ESXi host names to request a CSR for |
| `vmware_cert_request_san` | `[fqdn, short, ip]` | SAN types required for new and replayed VMware CSRs. An empty list uses the default. Use a subset for hosts that supply fewer SAN types. The CN must be the FQDN regardless of the subset. |
| `vmware_cert_fix_host_domain` | `true` | before making an ESXi CSR (request and renewal), set a missing DNS domain (or lower-case `hostName`) from the host's vCenter FQDN via `HostNetworkSystem.UpdateDnsConfig` (no SSH); skips DHCP DNS or mismatched names with `INFO SA-VMCERT-24` |
| `vmware_cert_request_force` | `true` | request CSRs regardless of days remaining (`forced - N days left`) |
| `vmware_cert_request_replace_pending` | `false` | `true` = overwrite a host's pending CSR key (warns: invalidates earlier in-flight CSRs) |
| `vmware_cert_request_maintenance` | `true` | enter maintenance mode before CSR on ESXi hosts (never powers off VMs) |
| `vmware_cert_maintenance_vsan_mode` | `ensureObjectAccessibility` | vSAN evacuation mode (`ensureObjectAccessibility`, `evacuateAllData`, `noAction`) |
| `vmware_cert_maintenance_timeout` | `1800` | seconds to wait for entering/exiting maintenance mode |
| `vmware_cert_request_exit_maintenance` | `false` | leave host in maintenance mode for install (`false`) or exit right after CSR (`true`) |
| `vmware_cert_request_servicenow` | `true` | order CSR via ServiceNow catalog item |
| `vmware_cert_request_email` | `[]` | recipients to email `.csr` + fingerprint summary via `site_email` |
| `vmware_cert_request_dir` | `""` | AAP path or SMB share (`\\server\share\folder`) to save `<host>/<host>.csr` + `request.json` |
| `vmware_cert_dir_auth` / `encrypt` / `port` | `negotiate` / `false` / `445` | SMB authentication, encryption, and TCP port |
| `vmware_cert_install_source` | `servicenow` | install source: `servicenow` (RITM) or `directory` (`<dir>/<host>/`) |
| `vmware_cert_install_dir` | `vmware_cert_request_dir` | directory or SMB share holding `<host>/` issued certs |
| `vmware_cert_install_for` | `[]` | target hosts for directory install (`[]` + search discovers subdirectories) |
| `vmware_cert_install_ritm` | `""` | the ServiceNow request (`RITM...`) to install from |
| `vmware_cert_install_search` | `false` | `true` = scan all matching ServiceNow requests or `<dir>/<host>/` subdirectories |
| `vmware_cert_install_verify_name` | `true` | verify issued cert SANs/CN match target host (`SA-VMCERT-13`) |
| `vmware_cert_install_tls_verify` | `true` | re-read ESXi TLS handshake on port `vmware_cert_install_host_port` and verify SHA-256 (`SA-VMCERT-17`) |
| `vmware_cert_install_host_port` | `443` | ESXi TLS port verified after install |
| `vmware_cert_install_exit_maintenance` | `true` | exit maintenance mode after install & TLS verify when host is healthy (`SA-VMCERT-07`) |
| `vmware_cert_install_trust_check` | `true` | verify DoD CA chain and add missing roots to vCenter (`SA-VMCERT-15`) |
| `vmware_cert_install_host_wait` | `300` | seconds until vCenter must show a host's new certificate |
| `vmware_cert_install_vcenter_wait` | `1800` | seconds until vCenter's port must serve its new certificate |
| `vmware_cert_only` | `[]` (all) | only these vCenters and hosts |

## ESXi certificates over SSH: the CSR on the host, the install after an approval

**Why.** ESXi 8.0 Update 3's certificate API takes a CSR's subject alternative names only from vSphere API 9.0 on.
Through vCenter, *VMware - certificate request* can therefore not give an 8.0 U3 host a certificate with
CN = FQDN and SAN = FQDN, short name, IP - the host answers a CSR without the names and the job refuses it
(`SA-VMCERT-23`). These three templates make the CSR **on the host itself**, with the host's own `openssl`, over SSH:

- the private key is made on the host and never leaves it (staged in `/etc/vmware/ssl`, 0400 root, kept across a reboot);
- the CSRs go to a file share you provide (`vmware_cert_request_dir`): `<run>/<host>.csr`, `request.json`, **one zip** for the PKI;
- no ServiceNow, no maintenance mode; the same survey questions as *VMware - certificate request* (the host pick list,
  the DNS domain fix, the share, replace) plus **Turn SSH off when done**;
- the job turns SSH on through vCenter for the run and off again when done - a host whose SSH was already on stays on;
- lockdown mode on, or not reported by vCenter: the host is refused (`SA-VMCERT-25`) - unless **Turn lockdown off for the
  run?** is `true` (1.159.3, `vmware_esxi_lockdown_off_for_run`, default `false`): then a host in **normal** lockdown is
  taken out of it **through vCenter** (`HostAccessManager.ChangeLockdownMode`; the VMware vCenter account needs
  **Host.Config.Settings** on the host - SSH itself needs Host.Config.NetService) right before SSH is turned on, and
  put back to **normal** at the end of the run - after SSH off, also when the run fails or a host cannot be reached - and
  read back. Each host says `LOCKDOWN | <host> | off for the run -> back on (normal) in vCenter <vc>`. Lockdown is
  **always** put back (1.159.3): **before** lockdown is turned off, each host is written to the share as a **lockdown
  record** (`<share>/lockdown-restore/`: the host, the vCenter it was picked under, the vCenter's instance UUID, the host's
  UUID, the run) and read back - one per host (the same host name under two vCenters: two records). The end of the run puts
  each back **host by host, with a retry** (`vmware_esxi_lockdown_back_retries`, `_delay`), acts only on the host whose
  recorded vCenter and host UUID match (another host behind the name, or a record without both UUIDs: refused, `SA-VMCERT-33`; lockdown is never turned off for a host whose UUIDs vCenter does not give), and removes the record once
  the host reads back normal. A run that dies anyway (a killed worker, a lost execution node) leaves its records: **every**
  run of the three ESXi jobs over SSH starts by putting such leftovers back - `LOCKDOWN LEFTOVER | <host> | ... [SA-VMCERT-36]`
  (a record younger than `vmware_esxi_lockdown_leftover_minutes`, default 180, may belong to a run still going: left, said).
  When port 443 serves the new certificate but vCenter will not reconnect the host, the old certificate is put back over SSH,
  the services restarted, the host reconnected, then lockdown put back (`SA-VMCERT-37`); a host that fails in the SSH step, or a verification step that fails, never ends the job
  before the restore - the job fails at the end with the reason. Settings the job would trip on later are checked before
  anything is changed (`SA-VMCERT-35`: `vmware_cert_csr_fields` must be a mapping; `vmware_cert_install_host_tls_map`
  ports whole numbers - `https` is refused). A host it could not put back:
  `FAILED | <host> | LOCKDOWN NOT PUT BACK ...` with the fix, and the job fails (`SA-VMCERT-34`). **Strict** lockdown is
  never changed (refused, `SA-VMCERT-25`); a host already out of lockdown is never touched. A dry run and the install's
  check step change nothing: `WOULD TURN LOCKDOWN OFF` / the READY line's step `would turn lockdown off for the run`.
  STIG: lockdown is a STIG setting (ESXi "lockdown mode must be enabled") - the job restores it to normal at the end, so the
  host is compliant again when the job is green; a red job with `LOCKDOWN NOT PUT BACK` needs the fix at once;
- the host's identity is checked on the host itself before anything is made, written or removed - by every script (the CSR,
  the install, the inspection, the finish): `esxcli system uuid get` must give the UUID vCenter has for the host (never blank,
  all zero, or shared by another host of that vCenter) AND `hostname -f` must be vCenter's name of the host (a short name on
  either side is compared label to label; vCenter naming the host by IP address: the UUID alone) - `SA-VMCERT-33` otherwise;
  an SSH address that leads to another host changes nothing there.

```workflow
[VMware - ESXi CSR over SSH]  the CSRs and the zip on the share
   |  you give the PKI the zip; it drops the certificates in the share's inbox
   v
[VMware - ESXi certificate install over SSH - check]  matches by PUBLIC KEY, checks, red ("NEEDS APPROVAL") when ready
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: vmware_esxi_ssh_install_plan
   |  Run on success
   v
[Approval]  "Install these?"
   |  Run on success
   v
[VMware - ESXi certificate install over SSH - approved]  over SSH: rui.crt + rui.key, hostd and vpxa restarted, verified; a failure puts the backup back
```

### What the CSR job does (`playbooks/vmware_esxi_ssh_csr.yml`)

Three plays. 1 (on the AAP side): the share can be written (`SA-VMCERT-09`); each picked host is one connected ESXi host
of the job's vCenters (`SA-VMCERT-04`, `SA-VMCERT-20`; a vCenter's own name is refused, `SA-VMCERT-31`), lockdown off
(`SA-VMCERT-25`), no earlier run with a pending CSR for it (`SA-VMCERT-19`, unless *Replace existing pending CSR* is
`true`); the names its certificate must carry (CN = its FQDN; SAN = FQDN, short name, management IP -
`vmware_cert_request_san`, the DNS domain fixed as the request job does, `vmware_cert_fix_host_domain`); SSH turned on
through vCenter where it is off. 2 (on each host, over SSH with the **Machine** credential - the host's local administrator,
`root`): one command: the host's UUID must be vCenter's (`SA-VMCERT-33`, nothing made otherwise); a fresh work folder
(`mktemp -d`, 0700, removed on every exit); the host's `openssl` makes a new RSA key (`vmware_esxi_ssh_key_bits`, 2048
default; 3072 or 4096) written once, with noclobber, as `/etc/vmware/ssl/rui-pending-<run>.key` (0400 root + the sticky bit -
the only place a key is ever written), `/sbin/auto-backup.sh` run, the CSR printed back - the key stays. 3 (AAP side): each CSR checked (its CN and SANs as planned, `SA-VMCERT-23`; the key's
public key the CSR's, `SA-VMCERT-12`) and written to the share; SSH off again where the job turned it on; one line per host:

```text
MADE | esx01.corp.example.mil | CN=esx01.corp.example.mil | SAN dns:esx01.corp.example.mil, dns:esx01, ip:192.0.2.10 | key /etc/vmware/ssl/rui-pending-esxi-ssh-20261204-1015-job4711.key (2048 bits, saved by auto-backup.sh) | public key sha256 3f9a... | host UUID 4c4c4544-... | esxi-ssh-20261204-1015-job4711/esx01.corp.example.mil.csr
ZIP | \\fileserver.corp.example.mil\pki\esxi\esxi-ssh-20261204-1015-job4711\esxi-ssh-20261204-1015-job4711.zip | the CSRs and request.json for the PKI
```

**Check** (a dry run) reads vCenter and the share, turns nothing on, makes and writes nothing: `WOULD MAKE | host | ...`.

**Where the key waits, and why it survives a reboot.** ESXi runs from a RAM disk; a file written anywhere under `/etc`
is gone at the next boot unless the host's configuration backup carries it. ESXi backs up the files of `/etc` that have
the **sticky bit** set: `/sbin/auto-backup.sh` (run every hour and at shutdown) tars them into `local.tgz` inside
`state.tgz` in the bootbank, and the boot restores them - that is how ESXi's own `rui.crt` and `rui.key` (both with the
sticky bit, `-r--r--r-T` / `-r--------T`) persist, and how VMware's own procedure for a custom certificate works ("replace
`/etc/vmware/ssl/rui.crt` and `rui.key`, then `/sbin/auto-backup.sh` or a graceful restart"). The staged key therefore
goes next to them, `chmod 1400` (0400 + sticky), and the job runs `/sbin/auto-backup.sh` itself right after - a host
that loses power before the next hourly backup still keeps the key. A key lost all the same (a backup that failed, a
host reinstalled, a person removed it) is caught by the install (`SA-VMCERT-27`): run the CSR job again. Sources:
Broadcom KB 2042141 *How to back up ESXi host configuration* (the `/sbin/auto-backup.sh` / `state.tgz` mechanism), Broadcom
KB 2001780 *Replacing default certificates with CA signed SSL certificates on ESXi* (`rui.crt` / `rui.key` in
`/etc/vmware/ssl`, the services restarted), the vSphere documentation *Back Up and Restore the ESXi Host Configuration*
and the ESXi file-system documentation on `/etc` persistence (files with the sticky bit are included in `local.tgz`).
A datastore path was not chosen - and is not a setting: shared datastores are read by every host, and a key must stay on its own host.

**The share.** One folder per run: `<share>/esxi-ssh-<YYYYmmdd-HHMM>-job<id>/` with `<host>.csr` per host,
`request.json` (the run, the time, the AAP job, the vCenters; per host: `host`, `vcenter`, `cn`, `sans`, `csr_file`,
`csr_sha256`, `public_key_sha256`, `key_path`, `key_bits`, `host_uuid`, `ssh_was_on`, `old_cert_sha256`, `old_cert_expires`,
`status` pending / installed / replaced), and `esxi-ssh-<...>.zip` (the CSRs and `request.json` - what you give the PKI).
The PKI's certificates go into the share's **inbox** (`vmware_esxi_ssh_inbox`, default the folder `inbox` under the
share): any file name, `.cer` / `.crt` / `.pem` / `.p7b` / `.der` / `.zip`, DER or PEM, a leaf alone or with its chain.
The request job's own `<host>/` folders may live on the same share; neither job touches the other's folders.

### The install workflow (`ESXi certificate install over SSH, with an approval`, workflow 53)

**The check** (`playbooks/vmware_esxi_ssh_install_check.yml`, reads only): every certificate in the inbox is matched to
its host **by public key** against the runs' `request.json` - never by file name. A match is checked (names, validity,
`cert_install_min_days` - `SA-VMCERT-13`, `SA-VMCERT-14`) and planned against vCenter: the host connected and out of
lockdown, `vpxd.certmgmt.mode` = `custom` (`SA-VMCERT-16` - else vCenter would put its own certificate back), the CA chain
trusted (`cert_install_ca_bundle` or vCenter's trusted roots, `SA-VMCERT-15`; a chain in the bundle but not yet in
vCenter is added by the install). One line per certificate: `READY` (the steps), `HELD` (why, with its code),
`UNMATCHED` (a certificate matching no pending key - listed, never installed, `SA-VMCERT-32`), `INSTALLED ALREADY`,
`WAITING` (a run with nothing in the inbox yet). Ready ones go to the approval (`vmware_esxi_ssh_install_plan`) and the
job fails on purpose: `NEEDS APPROVAL`.

**The approved install** (`playbooks/vmware_esxi_ssh_install_approved.yml`): each certificate planned again (the same
checks - still ready, or `REFUSED`; the host's UUID must still be the one recorded at the CSR, `SA-VMCERT-33`); the CA
chain added to vCenter's trusted roots when missing; SSH on. Then, per host, ONE script over SSH: the host's UUID checked
again on the host; the staged key must be there (`SA-VMCERT-27`) and match the certificate's public key (`SA-VMCERT-28`) -
nothing is written otherwise; `rui.crt` and `rui.key` backed up as `rui.crt.<stamp>.bak` / `rui.key.<stamp>.bak` (0400 +
sticky, kept for a person; the pre-install certificate's fingerprint noted); the new pair written beside the old one and
renamed into place - `rui.crt` = the leaf **and every supplied certificate that is not a root** in chain order (a root =
self-signed by signature, so a rollover intermediate with its own name as issuer stays in; ESXi serves the file as the TLS chain), `rui.key` = the staged key; `/sbin/auto-backup.sh`; `hostd`, `vpxa` **and `rhttpproxy`**
restarted (on ESXi 8 it is `rhttpproxy` that serves port 443 - Broadcom KB 377969; without its restart the old
certificate stays on 443). From the first rename on, any failure or a lost SSH session puts the backup back inside the
same script (a trap). A rename that fails during a put-back stops it there: nothing is saved to the bootbank and no service is
restarted on a mismatched pair - the line names the files (`SA-VMCERT-30`). `/sbin/auto-backup.sh` missing or not executable
during a put-back counts as not saved (`SA-VMCERT-30`). Then port 443 must serve the new certificate (`vmware_cert_install_host_port`,
`vmware_cert_install_host_tls_map`) - checked on its own, vCenter reachable or not; vCenter must show the host connected
(reconnected with the new thumbprint - vSphere's colon-separated SHA-1 - when it dropped) and show the certificate
(`vmware_esxi_ssh_vcenter_shows`). `INSTALLED` needs all three. Port 443 not serving it: the backup is **put back** over
SSH (vCenter or not), the services restarted again, the host reconnected, the put-back verified against the pre-install
fingerprint, and the line says `PUT BACK` (`SA-VMCERT-29`; `FAILED` with `SA-VMCERT-30` when the put-back failed, or when
`auto-backup.sh` failed during it - a reboot would bring the failed pair back; what to do by hand is in the line). The
certificate live but vCenter not showing the host connected with it (a reconnect that failed): `FAILED` with the step to
take in the vSphere Client - the certificate stays, the staged key stays, nothing is recorded as installed. A script that
ended without a status (the session dropped): the live pair is inspected on the host - certificate and key that do not
match are put back from the backup; a matching pair that port 443 does not serve gets `rhttpproxy` started, and when it
still does not serve the new pair, the backup is put back. After a verified install the staged key is removed and the run's `request.json` says `installed`.
SSH off again where the job turned it on - whatever happened before (an always path; a start call that timed out counts
as turned on): the host's own last command turns it off (`vim-cmd hostsvc/disable_ssh`, else `/etc/init.d/SSH stop`) - the
way that still works when vCenter cannot reach the host after its certificate changed - and vCenter's service API is asked
afterwards; the line says which way it went. **No maintenance mode**: the host stays in use and its VMs keep running; the restarts show the host
disconnected in vCenter for a moment (vCenter's own agent reconnects; the job reconnects it when it does not).

```text
INSTALLED | esx01.corp.example.mil | serial 5A17, expires 2027-12-04 10:15 UTC, sha256 6e22... | port 443 serves it; vCenter vc01.corp.example.mil shows it | backup rui.crt/rui.key.20261204-101500.bak kept on the host | staged key removed
PUT BACK | esx02.corp.example.mil | installed, but after 300 s port 443 does not answer (...): the services did not come back with the certificate (restart exit codes: hostd 0, vpxa 0, rhttpproxy 1) | the old certificate is back (port 443 serves it) | the staged key stays for another try [SA-VMCERT-29]
```

### Set it up

1. **The share** (`vmware_cert_request_dir`, in `group_vars/all.yml` or the survey): a folder on a Windows file share
   (`\\fileserver.corp.example.mil\pki\esxi`, the **Windows file share** credential - see *Shared pending requests and
   directory access* above) or a persistent path on the execution nodes. Make the folder `inbox` in it once (the PKI
   drops the issued certificates there; `vmware_esxi_ssh_inbox` names another folder or path).
2. **The credentials**: *VMware vCenter* (reads the hosts, starts and stops the SSH service - `Host.Config.Settings`;
   reconnects the host - `Host.Config.Connection`; reads and adds trusted roots - CAAdmins or Certificate Management), a
   **Machine** credential with the ESXi local administrator (`root`) and its password or SSH key - the same account on
   every host of a run; *Windows file share* when the share is SMB. Lockdown mode: answer **Turn lockdown off for the run?**
   `true` (1.159.3, normal lockdown only), or set Lockdown Mode to Disabled in vCenter for the run - otherwise the job
   refuses a host in lockdown (or whose lockdown state vCenter does not report) and changes nothing. The hosts' Exception
   Users are not read: an account on that list is refused all the same. The vCenter account also reads the hosts' UUID (`hardware.systemInfo.uuid`, any
   read-only role) - the SSH steps check it on the host first.
3. **The templates and the workflow**: run **AAP - set up job templates** with
   `aap_templates_only: ["VMware - ESXi CSR over SSH", "VMware - ESXi certificate install over SSH - check", "VMware - ESXi certificate install over SSH - approved", "ESXi certificate install over SSH, with an approval"]`
   (the settings files: [aap/extra_vars/vmware_esxi_ssh_csr.yml](../aap/extra_vars/vmware_esxi_ssh_csr.yml),
   [vmware_esxi_ssh_install_check.yml](../aap/extra_vars/vmware_esxi_ssh_install_check.yml),
   [vmware_esxi_ssh_install_approved.yml](../aap/extra_vars/vmware_esxi_ssh_install_approved.yml)). No Limit on any of
   them; **Job type** prompted on the CSR template (try it as Check). By hand: workflow 53 in
   [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#53-esxi-certificate-install-over-ssh-with-an-approval).
4. **The pick list**: *VM - refresh the pick lists* fills the CSR template's host question too
   (`vm_pick_cert_request_templates` has it by default) - run it once after step 3.
5. **`vpxd.certmgmt.mode` = `custom`** on each vCenter whose hosts get PKI certificates (as for the install workflow above).
6. **The execution environment** needs `sshpass` for a password Machine credential (every site EE has it) and TCP 22 open
   from the execution nodes to the hosts. A host whose vCenter name does not resolve there: `vmware_esxi_ssh_address_map`.
7. **Try it**: the CSR template as **Check** for one host (`WOULD MAKE | ...`), then for real; give the PKI the zip; put
   the certificate in the inbox; the workflow (`READY`, approve, `INSTALLED`).

### Step by step: request -> PKI -> install

1. Launch **VMware - ESXi CSR over SSH**: pick the hosts, keep *Turn SSH off when done* = `true`, run (Check first).
   Note the `ZIP` line: `<share>/<run>/<run>.zip`.
2. Give the PKI the zip (its CSRs are the hosts'; `request.json` says which is which). Ask for the certificate as
   `.cer`/`.p7b` with the chain, or keep the DoD CA bundle in `cert_install_ca_bundle`.
3. Put what the PKI returns into the share's `inbox` - any name; a zip of several is fine.
4. Launch the workflow **ESXi certificate install over SSH, with an approval**: the check's lines say `READY | host |
   ...` for each certificate that matched a pending key; approve.
5. Read the install's lines: `INSTALLED` with the new serial and expiry, or `PUT BACK` / `REFUSED` with the code and what
   to do. The backups `rui.crt.<stamp>.bak` / `rui.key.<stamp>.bak` stay in `/etc/vmware/ssl` on the host - remove them
   when you are sure.
6. The inbox: remove the installed certificates (the check says `INSTALLED ALREADY` for them until you do).

| Setting | Default | What it does |
|---|---|---|
| `vmware_cert_request_for` | `[]` | the CSR job: the ESXi hosts (the survey's pick list; exact names) |
| `vmware_cert_request_dir` | `""` | the share: `<run>/<host>.csr`, `request.json`, the zip; the inbox under it |
| `vmware_cert_request_replace_pending` | `false` | `true` = a new CSR for a host with a pending one (the earlier run marked replaced, its key removed from the host) |
| `vmware_cert_request_san` / `vmware_cert_fix_host_domain` / `vmware_cert_csr_fields` | as the request job | the names and subject fields of the CSR (`[host]` = the names the host gives, unchecked - a lab) |
| `vmware_esxi_ssh_key_bits` | `2048` | the RSA key the host makes: 2048, 3072 or 4096 |
| `vmware_esxi_ssh_manage` | `true` | SSH started through vCenter for the run and stopped when done (off again whatever happened); `false` = SSH is managed elsewhere (assumed on, never touched). Lockdown must be reported off either way |
| `vmware_esxi_ssh_off_after` | `true` | the survey's *Turn SSH off when done*; a host whose SSH was on stays on either way |
| `vmware_esxi_lockdown_off_for_run` | `false` | the survey's *Turn lockdown off for the run?* (1.159.3): `true` = a host in **normal** lockdown is taken out of it through vCenter before SSH, put back to normal at the end (see "Lockdown mode" above); strict stays refused |
| `vmware_esxi_ssh_address_map` | `{}` | `{name: address or address:port}` to SSH to when the host's vCenter name does not resolve |
| `vmware_esxi_ssh_inbox` | `inbox` | the PKI's inbox: a folder under the share, or a path / UNC of its own |
| `vmware_esxi_ssh_vcenter_shows` | `true` | the install: vCenter must show the new certificate for `INSTALLED` (`false` = a lab setting: connected is enough; what vCenter shows is reported) |
| `vmware_cert_install_dir` | the request share | the install: the share with the runs and the inbox |
| `vmware_cert_install_host_wait` / `host_port` / `host_tls_map` | `300` / `443` / `{}` | the verification: seconds, the port, where to read it instead (a NAT, a lab) |
| `vmware_cert_install_trust_check` / `cert_install_ca_bundle` / `cert_install_min_days` / `cert_install_fewer_names` / `vmware_cert_install_verify_name` | as the install workflow | the certificate checks |

### Troubleshooting (`SA-VMCERT-25`..`SA-VMCERT-37`, and the codes shared with the other certificate jobs)

| Code | Meaning | One-line fix |
|---|---|---|
| `SA-VMCERT-25` | The host is in lockdown mode (normal or strict), or vCenter did not report its lockdown state (refused either way, whatever `vmware_esxi_ssh_manage`) | Answer **Turn lockdown off for the run?** `true` (normal lockdown only; strict is never changed), or set Lockdown Mode to Disabled in vCenter for the run (strict: only that). The Exception Users list is not read: adding the account there does not help. No such question on the survey: run **AAP - set up job templates** with `aap_templates_only` naming the template (1.159.3) |
| `SA-VMCERT-34` | Lockdown could not be turned off for the run, or was NOT put back to normal at the end (the change did not hold when read back) | Put it back by hand at once: vSphere Client > the host > Configure > System > Security Profile > Lockdown Mode > Edit > Normal; give the VMware vCenter account Host.Config.Settings |
| `SA-VMCERT-35` | A setting is not in the form the job needs - checked before anything is changed: `vmware_cert_csr_fields` is not a mapping (e.g. a string `O=Example`), or a `vmware_cert_install_host_tls_map` entry has a port that is not a whole number 1-65535 (e.g. `port: https`) | Correct it in the survey or the Variables (`vmware_cert_csr_fields: {organization: Example Org, country: US}`; `vmware_cert_install_host_tls_map: {esx01.corp.example.mil: {host: 192.0.2.10, port: 443}}`) and run again |
| `SA-VMCERT-36` | Lockdown left off by an earlier run (it died before its end put lockdown back) was put back to normal at the start of this run, from its record on the share (`lockdown-restore/`) | Nothing to do for the host; look at why that run died (its AAP job number is on the line) |
| `SA-VMCERT-37` | Port 443 served the new certificate, but vCenter would not reconnect the host with it: the old certificate was put back over SSH, the services restarted, the host reconnected, lockdown put back | Check that vCenter trusts the issuer (the CA chain in vCenter's trusted roots), then run the workflow again |
| `SA-VMCERT-26` | The SSH step failed: the login, the connection, a script that ended without a status (the host is then inspected), or vCenter gave no SSH service state | Attach the Machine credential (root, its password or key); keep `vmware_esxi_ssh_manage` on (or SSH on); open TCP 22 from the execution nodes; `vmware_esxi_ssh_address_map` when the name does not resolve |
| `SA-VMCERT-27` | The staged key is gone from the host (removed, or lost at a reboot before `auto-backup.sh` ran) | Run **VMware - ESXi CSR over SSH** again and have the PKI issue a new certificate; nothing was changed on the host |
| `SA-VMCERT-28` | The staged key does not match the certificate's public key | Run the CSR job again (or install the certificate issued for this key); nothing was changed on the host |
| `SA-VMCERT-29` | The install failed (port 443 did not serve the new certificate after the restarts, or the swap failed) and the backup was put back - verified against the pre-install fingerprint | Look at `/var/log/hostd.log` and `/var/log/rhttpproxy.log` on the host, then run the workflow again - the staged key is still there |
| `SA-VMCERT-30` | The install failed and the put-back failed too, or `auto-backup.sh` failed during the put-back (a reboot would bring the failed pair back) | On the host (SSH or the DCUI): copy `/etc/vmware/ssl/rui.crt.<stamp>.bak` and `rui.key.<stamp>.bak` over `rui.crt` / `rui.key`, `/sbin/auto-backup.sh`, `/etc/init.d/hostd restart; /etc/init.d/vpxa restart; /etc/init.d/rhttpproxy restart`, reconnect the host in vCenter |
| `SA-VMCERT-31` | A picked name is a vCenter, not an ESXi host | Pick ESXi hosts only; vCenter's own certificate goes through *VMware - certificate request* and its install workflow |
| `SA-VMCERT-32` | A certificate in the inbox matches no pending CSR key | Listed, never installed: remove it from the inbox, or run the CSR job for its host first |
| `SA-VMCERT-33` | The host reached over SSH is not the host vCenter names (its UUID or its `hostname -f` differs; or vCenter gave no, an all-zero or a shared UUID, or the run's `request.json` lacks it) | `vmware_esxi_ssh_address_map`, DNS: the address must lead to that host; nothing was made or written |
| `SA-VMCERT-01` / `-02` | No host picked / no share | Pick the hosts; set `vmware_cert_request_dir` |
| `SA-VMCERT-04` / `-20` | No such connected host / several of the name | The exact name as vCenter has it; `vmware_vcenters` |
| `SA-VMCERT-09` / `-21` | The share cannot be written / is not persistent | The path, the *Windows file share* credential, Modify rights; an SMB share or a persistent mount |
| `SA-VMCERT-12` / `-13` / `-14` / `-15` / `-16` | Key, names, validity, chain, `vpxd.certmgmt.mode` | As in the table above (*Troubleshooting `SA-VMCERT-xx`*) |
| `SA-VMCERT-19` | A pending CSR of an earlier run for the host | Install that certificate, or *Replace existing pending CSR* = `true` (the earlier CSR is dead then) |
| `SA-VMCERT-23` | The CSR the host made lacks a planned name, or the host has no FQDN / management IP | The DNS and management network settings of the host; `vmware_cert_request_san` |

## Certificate mode history

**VMware - certificate mode history** (`playbooks/vmware_cert_mode_history.yml`) is a read-only audit job for answering
when a vCenter's `vpxd.certmgmt.mode` changed (for example, `custom` back to `vmca`) and who did it. No SSH is used.

### What it reads (pyVmomi only)

1. **Current option (`OptionManager`):** ONLY `vpxd.certmgmt.mode`, plus `event.maxAge` / `task.maxAge` retention settings.
2. **Retained task and event history (`TaskManager` / `EventManager`, paged):** `OptionManager.updateValues` tasks and
   events mentioning `certmgmt`, returning only time, user, client IP, user agent, redacted description, `description_id`,
   entity, task state, and the structured `vpxd.certmgmt.mode` `OptionValue` key and new value (no other arguments). Reports
   the oldest event read (vCenter retains ~30 days by default).
3. **ESXi host certificates (`site_vmware_certs` read):** each host's issuer, VMCA vs Custom CA (`vmware_cert_vmca_issuers`),
   and certificate `not-before` date showing when the host certificate took effect.
4. **vCenter `vpxd` logs without SSH (`site_vmware_logs` / `DiagnosticManager`):** scans `vpxd` logs for lines matching
   `vmware_cert_mode_log_match` (default `certmgmt`) inside `vmware_cert_mode_hours` (default `720` = 30 days). Matched lines
   are shown as `mentions vpxd.certmgmt.mode`, with the first whole-word value (`vmca`, `custom`, or `thumbprint`)
   within 40 characters after the setting name on that line, if present. The original log text is never shown.
   Log lines never confirm a
   change. If the account lacks **Global > Diagnostics** or logs rotated out, the report emits one coded line (`SA-VMCMODE-02`)
   and the job stays green.

### Confirmed vs UNCONFIRMED

- **Confirmed:** ONLY a completed (`state == success`) vCenter `OptionManager.updateValues` **task** whose structured
  `OptionValue` changed-option list contains an entry with key exactly `vpxd.certmgmt.mode` (new value = that entry's value
  only; user = the task's own user). Newest qualifying task wins.
- **UNCONFIRMED:** everything else — including `vpxd` log lines (shown as evidence only, never confirm), running/queued/error
  tasks, task-start or general events, notes/description text, generic `OptionManager.updateValues` tasks without a structured
  `vpxd.certmgmt.mode` entry, or ESXi host issuer shifts. The report displays **UNCONFIRMED**, lists users active within ±15
  minutes as **Active around then**, and never names an unconfirmed user as the changer.
- **Job exit status:** the job never fails because logs, task/event history, or individual host certificates are missing;
  it fails only with `SA-VMCMODE-01` when no vCenter is reachable.

### Optional ACT review

Set `vmware_cert_mode_act: true` (off by default; also a survey choice) and attach an **ACT model key** credential to
append a per-vCenter **ACT review** card (`ACT opinion - not evidence`). Each confirmed vCenter is reviewed strictly from its
own records in evidence mode (no commands). For any vCenter that is not **CONFIRMED**, the ACT card shows only
`ACT opinion not shown: the change is not confirmed` with no model text at all.

### Settings

| Setting | Default | What it does |
|---|---|---|
| `vmware_cert_mode_vcenters` | `[]` | optional vCenters to inspect (`[]` = `VMWARE_HOST` + `vmware_vcenters`) |
| `vmware_cert_mode_hours` | `720` | lookback window in hours for tasks, events, and `vpxd` logs (`720` = 30 days) |
| `vmware_cert_mode_log_match` | `"certmgmt"` | case-insensitive regex matched against `vpxd` logs via `DiagnosticManager` |
| `vmware_cert_mode_log_read_lines` | `50000` | maximum lines read back from the end of each `vpxd` log |
| `vmware_cert_mode_log_max_lines` | `200` | maximum matched `certmgmt` lines kept per `vpxd` log |
| `vmware_cert_mode_max_events` | `10000` | maximum API events scanned per vCenter |
| `vmware_cert_mode_max_tasks` | `5000` | maximum API tasks scanned per vCenter |
| `vmware_cert_mode_act` | `false` | enable optional ACT review card at the end of the report (needs **ACT model key**) |
| `vmware_cert_mode_act_model_timeout` | `site_act_model_timeout` (`600`) | seconds ACT may take for its review |

### Troubleshooting (`SA-VMCMODE-01`..`SA-VMCMODE-08`)

| Code | Meaning | Fix |
|---|---|---|
| <a id="sa-vmcmode-01"></a>`SA-VMCMODE-01` | No vCenter reachable (job fails) | Verify the **VMware vCenter** credential, `vmware_vcenters`, and network/TLS reachability (`vmware_validate_certs`). |
| <a id="sa-vmcmode-02"></a>`SA-VMCMODE-02` | `vpxd` logs unreadable via `DiagnosticManager` (job stays green) | Grant **Global > Diagnostics** on the vCenter root inventory, or check rotated logs / syslog archives. |
| <a id="sa-vmcmode-03"></a>`SA-VMCMODE-03` | Task or event history unreadable or empty in window (job stays green) | Verify Read-only permission on the vCenter root and check `event.maxAge` / `task.maxAge` (default 30 days). |
| <a id="sa-vmcmode-04"></a>`SA-VMCMODE-04` | `vpxd.certmgmt.mode` option unreadable or unset (defaulted to `vmca`) | Check `OptionManager` read access in vCenter > Configure > Advanced Settings. |
| <a id="sa-vmcmode-05"></a>`SA-VMCMODE-05` | One or more ESXi host certificates or vCenters could not be read (job stays green) | Check host connection state in vCenter and `vmware_vcenters` reachability. |
| <a id="sa-vmcmode-06"></a>`SA-VMCMODE-06` | ACT review enabled (`vmware_cert_mode_act: true`) but no answer returned (job stays green) | Attach an **ACT model key** credential, confirm `site_act_enabled: true`, and check model URL reachability. |
| <a id="sa-vmcmode-07"></a>`SA-VMCMODE-07` | Task or event history hit the per-vCenter scan cap | Narrow `vmware_cert_mode_hours` or raise `vmware_cert_mode_max_events` / `vmware_cert_mode_max_tasks`. |
| <a id="sa-vmcmode-08"></a>`SA-VMCMODE-08` | Requested vCenter name matched none of the read vCenters | Check the spelling in `vmware_cert_mode_vcenters` and `vmware_vcenters`. |

## Email the report

Every VMware job can email its result: the secure boot report its whole list, the other jobs what
they did. Email is off until there is an address to send to.

**Step 1 - ask your mail admins** for:
- the mail relay's name and port (e.g. `smtp.yoursite.mil`, port 25);
- whether it uses encryption: STARTTLS (usual on 25 and 587), SSL (port 465), or none;
- whether it needs a login, or instead accepts mail from allowed servers. Then the **AAP server's
  IP address** must be on its allowed list: the email leaves from the AAP server (with separate
  AAP execution nodes, from the node that runs the job - list those);
- which sender address to use (e.g. `aap-noreply@yoursite.mil`).

**Step 2 - the relay, in your `playbooks/group_vars/all.yml`** (VS Code, then Commit and Sync
Changes; AAP picks it up at the next project sync):

```yaml
report_email_smtp_host: smtp.yoursite.mil       # the relay from step 1
report_email_from: aap-noreply@yoursite.mil     # the sender from step 1
```

Add these lines only when step 1 says so:

| The relay | Add to `all.yml` |
|---|---|
| port 25 or 587 with STARTTLS | nothing: that is the default |
| a port other than 25 | `report_email_smtp_port: 587` (its port) |
| SSL on port 465 | `report_email_smtp_port: 465` and `report_email_security: ssl` |
| no encryption at all | `report_email_security: none` (then no login can be used) |
| its certificate is from your own CA (DoD) and the job says `certificate verify failed` | put the CA certificate (`.pem`, public) at `playbooks/files/ca/smtp-ca.pem` in the repository, `report_email_ca_path: "{{ playbook_dir }}/files/ca/smtp-ca.pem"`, and the line `playbooks/files/ca/` in `.site-local` (so an update keeps it) |

**Step 3 - only if the relay needs a login:** a credential, so the password stays out of Git.
1. AAP: **Automation Execution > Infrastructure > Credential Types > Create credential type**. Name
   it `SMTP relay`. Paste the `inputs:` part of `aap/credential_types/smtp_relay.yml` into **Input
   configuration** and the `injectors:` part into **Injector configuration**. Save.
2. **Credentials > Create credential**: type **SMTP relay**, the user name and password. Save.
3. On each VMware template: **Edit > Credentials**, add it next to the vCenter credential.

**Step 4 - who gets it.** One of:
- every VMware job, always: `report_email_to: [vmteam@yoursite.mil]` in `all.yml`;
- one template: its **Variables** box, `report_email_to: vmteam@yoursite.mil, ops@yoursite.mil`;
- whoever launches it: a survey question, variable `report_email_to`, type **Text**, not required.
  Left empty = no email.

Several addresses: separate them with commas. Copies: `report_email_cc`, the same way.

**Step 5 - test it** with the secure boot report: it only reads, so it is safe to run any time.
Launch it with `report_email_to` set. In the job output, the task **Email | result** says
`emailed "[AAP] VMware secure boot report: ..." to vmteam@yoursite.mil`, and the email arrives.

The other reports (health checks, certificate reports, ...) email the same way:
[EMAIL_REPORTS.md](EMAIL_REPORTS.md) lists them, and explains when a report job is green or red.

**What arrives:** a formatted email, subject `[AAP] VMware secure boot report: 29 VM(s) to fix` (or
`[AAP] VM restart: web01`, `[AAP] VM snapshot before-patch: web01`, ...). The secure boot report has
number boxes (VMs checked, secure boot on / off, BIOS) and a table per problem: each VM with its
folder, ESXi host, guest host name, IP, power state and guest OS - so VMs with the same name can be
told apart. At the end: the AAP job, who started it, when, and which vCenter. The email also carries
a plain-text copy. A dry run (Check) sends nothing; it says `DRY RUN: would email ...`. To change
the look of the email: [EMAIL_REPORTS.md](EMAIL_REPORTS.md).

The same report is in the job's **Details > Artifacts** (`vm_report`, and for the secure boot report
`vm_secure_boot` with every VM's details), which is also what the next step of a workflow receives.

**If it fails**, the job fails (so nobody misses it) and says why:

| The job says | Fix |
|---|---|
| `set report_email_smtp_host ... and report_email_from` | step 2 is missing (or not synced to AAP yet) |
| `could not send the email through ...: [Errno 111] Connection refused` / `timed out` | wrong name or port, or a firewall between the AAP server and the relay |
| `does not offer STARTTLS` | the relay uses SSL (port 465) or no encryption: see step 2 |
| `TLS with the mail relay ... failed: ... certificate verify failed` | your own CA: the last row of step 2 |
| `refused the login` | the user name or password in the SMTP relay credential |
| `could not send ...: 530 ... authentication required` | the relay needs a login (step 3), or the AAP server's IP on its allowed list |
| `refused every recipient` / `(refused: x@...)` | the relay does not accept that address (wrong address, or outside mail not allowed) |
| `the password would cross the network unencrypted` | a login with `report_email_security: none`: use starttls or ssl |

AAP's own **Notifications** (the template's Notifications tab) only say that a job succeeded or
failed. This sends the report itself.

## What you see

- **restart:** `Restart requested for (operating system restart through VMware Tools): web01`.
  The job does not wait for the server to come back up; check its services afterwards, or run
  the health check.
- **shut down:** `Shut down (...): web01.`, once the VM is off (up to `vm_power_timeout`, 600 s).
  VMs that were already off are listed as such.
- **snapshot:** `Took snapshot "before-patch" (no memory) of: web01`.
- **delete snapshot:** `web01: deleted before-patch`. If the name is not there:
  `no snapshot named "x" (it has: ...)`.
- **notes:** the notes `BEFORE` and `AFTER`, for each VM.
- **change VLAN:** `web01: Network adapter 2 moved VLAN200`, or `already on VLAN200`.
- **secure boot report:** a count, then one line per VM to fix, with what to do.
- **datastore report, snapshot report, alarms report:** the report as text (the same tables as the
  email), with the counts in the task name, e.g.
  `VMware alarms report: 1 critical, 2 warning alarm(s), 47 failed login(s) (events: last 24 h)`.
- **alarms ACT analysis:** `VMware alarms ACT analysis: likely causes and fixes for 12 problem(s)`,
  then one row per problem with ACT's cause, fix and confidence.

**Refusals, and what to do:**
- `VMware Tools is not running`: a `guest` restart or shutdown cannot work. Fix Tools, or use
  `hard` if losing unsaved data is acceptable.
- `No VM is named ...`: names are exact (case included), with no wildcards.
- `2 VMs are named ...`: rename one, or set `vmware_datacenter` if they are in different
  datacenters.
- `Refused: ... is the AAP server or a protected VM`: by design. Do it in vCenter yourself.

## Troubleshooting

Find the message in the job's output (the red task near the end), or in the email, then do what
the last column says.

### SA-RIGHT-01

*VM - right-sizing report* used vCenter history for the whole run. This single information line does
not fail the job. With no Report database credential, attach a reader or writer to use stored values,
or set `vm_rightsize_db: false` to skip the check. For a connection error, check the credential, TLS,
`vm_metrics_db_timeout` and PyMySQL in the execution environment. For missing tables, start
[VM - collect performance](#vm-performance-history) on the same database. For read errors or a missing
or unsupported version, check SELECT on `vm_metric_day` and `schema_version`, the `vm_metrics` version
(1) and the collector release. An empty sample blob also triggers fallback for the whole report.
Only SQL NULL means the counter was not collected. The report never creates or repairs tables.

### SA-VMET-01

*VM - collect performance* cannot find the report writer. Check the template's **Report database** credential
and its host, user and password fields. Attach the writer credential and run again. The job stops before reading vCenter.

### SA-VMET-02

The named vCenter could not be read or returned no five-minute data for any powered-on VM. Check its
error and note in the job output, verify the credential and read access, and check that the 300-second
interval is enabled. Run again within 24 hours to fill gaps.

### SA-VMET-03

The collector could not get the database lock within two seconds. Check for another *VM - collect performance*
run using this report database. Wait for it to finish and retry. The blocked run changes nothing.

### Every VMware job

| You see | It means | Do |
|---|---|---|
| `No vCenter to talk to: attach a credential of type "VMware vCenter"` | the template has no vCenter credential | Template → Edit → Credentials → add your **VMware vCenter** credential |
| `vCenter ... refused the login` | the message says which: no domain in the user name (a local vCenter account is `name@vsphere.local`), a wrong user name or password, a locked account or an expired password - or that vCenter does not know the account (the jobs log in to every vCenter of `vmware_vcenters` with it; a `vsphere.local` account works only on the vCenters of its own single sign-on domain, in linked mode) | fix the credential (type **VMware vCenter**); log in to the vSphere Client of **that** vCenter with the same account to test it. The deploy stops when any vCenter refuses: it checks the new name is free in all of them |
| `vCenter ... accepted the login, but the account has no permission in that vCenter` (before: `NoPermission ... System.View ... group-d1`) | the account logs in (single sign-on) but has no role anywhere in that vCenter, so vCenter refuses the session | give it its role there: a **Global Permission** (Administration > Access Control > Global Permissions, Propagate to children) covers every vCenter of its single sign-on domain. Read-only is enough on a vCenter the job only reads - the deploy reads every vCenter of `vmware_vcenters` to check the new name |
| `Could not connect to vCenter ...: ... CERTIFICATE_VERIFY_FAILED` | the execution environment does not trust vCenter's certificate | add vCenter's CA to the execution environment; to test only, `vmware_validate_certs: false` in the template's Variables |
| `Could not connect to vCenter ...: timed out` or `Connection refused` | the AAP node cannot reach vCenter on port 443 | a firewall rule from the AAP node (or execution node) to vCenter, port 443 |
| `pyVmomi is not installed in the execution environment`, or `couldn't resolve module/action 'vmware.vmware...'` | the template uses an execution environment without the VMware parts | pick your VMware execution environment on the template ("Before you start", step 1) |
| A VM, host or datastore you see in vSphere is missing from a report | the vCenter account cannot see it | give its role on that folder or cluster, with **Propagate to children** ("Before you start", step 2) |
| A whole vCenter's datacenters and clusters are missing (the vSphere Client shows two or more vCenters) | the jobs read the credential's vCenter, plus only those in `vmware_vcenters` | `vmware_vcenters: [vc01..., vc02...]` in `all.yml` ("Before you start", step 5) |
| Red **vCenters not read** on top, `- 1 vCenter(s) not read` in the title (the job failed at `every vCenter was read` only with `vmware_vcenter_fail_unread: true`) | that vCenter could not be reached, or refused the login; the rest of the report covers the others | the reason is in the row: `refused the login` = the account is not known there (in linked mode: give it a Global Permission); `timed out` / `Connection refused` = a firewall rule to that vCenter, port 443 |
| `Could not find imported module support code for ... site_vmware_... Looked for ... ansible.module_utils.site_vcenters` | the folder `roles/vmware_vm/module_utils/` is missing: an update copied the changed files but not that new folder | copy `roles/vmware_vm/module_utils/` from the release into your repository, commit, sync the project |
| `the same vCenter as ...: read once` in the artifacts | a vCenter listed twice (a short name and its FQDN, or its IP) | nothing: it is read once |
| `Refused: ... is the AAP server or a protected VM` | by design | do it in vCenter yourself |
| `report_time_zone ... is not a time zone this execution environment knows: times are in UTC` | a misspelt name, or an execution environment without time zone data | a name as `timedatectl list-timezones` prints it (`America/New_York`, `Europe/London`); if the name is right, add `tzdata` to the execution environment's build |
| A report's time and a host's log time differ | the time zone, the event, or the host's clock | health report: "Times and clocks" above |

### VM inventory report

| You see | It means | Do |
|---|---|---|
| Every VM in *VMs without encryption, EFI or vTPM* as not encrypted, though some are | the account cannot see VM Encryption on them, or they use vSAN encryption (the datastore's, not the VM's: vCenter gives the VM no key ID) | look at one in the vSphere Client: VM > Summary > *VM Encryption*. vSAN encryption is not VM Encryption - the report counts only the VM's own |
| vTPM `?` | vCenter gave no `tpmPresent` for that VM and its devices could not be read | look at the VM's hardware in the vSphere Client (Virtual TPM); a vCenter before 6.7 reads it from the devices - a later run usually has it |
| A VM table scrolls sideways on the website | more columns shown than fit (Columns: *Show all*, or a narrow window) | take some off with **Columns** (kept in your browser), put the sections list away (its `<<` button), or set `vm_inventory_hidden_columns` for everyone |
| The website's VM tables have no Enc / SB / vTPM columns | `vm_inventory_security: false`, or `report_web_theme` is not atlas, brief or ops (the other looks show the email's tables) | set `vm_inventory_security: true`; use the atlas, brief or ops look |

### Datastore and snapshot reports, snapshot cleanup

| You see | It means | Do |
|---|---|---|
| The datastore heading still says 80% | `vm_datastore_warn_pct: 80` is set somewhere (it wins over the default 85) | remove it from `all.yml` and the template's Variables, or set the number you want |
| `vm_snapshot_max_age_days must be a number of days` | a survey or variable answer like `three` | a number: `1`, `2`, `3` |
| The snapshot report says 3 days although you set 2 (or the default is now 5) | in the workflow, the **survey answer** wins over the template's Variables and the default - a survey made from an earlier release still has Default `3` | change the survey's answer or its Default (section "Snapshots") |
| `Refused: N snapshots are older than ... - more than vm_snapshot_cleanup_max` | more than 50 at once (often a wrong number of days) | check the days; for a big cleanup on purpose, raise `vm_snapshot_cleanup_max` |
| `NOT DELETED ...: no longer there, or no longer old enough / now kept` | the snapshot changed between the report and the approval | nothing: it is safe. Run the workflow again |
| `Taken by` says `unknown` | vCenter no longer keeps the event (often after 30 days) | nothing: the snapshot's description may name the AAP user |
| `HELD BACK ...: its name has none of: Patching, Patches, Patch` | `vm_snapshot_cleanup_name_words` is set: only those names are cleaned up | nothing, if that is what you want; `[]` = any name |
| A patching snapshot was not deleted | it is younger than `vm_snapshot_max_age_days` (it waits), its name or description says keep, or the word is only in its **description** (only the name counts) | read its line in the job output: `HELD BACK` gives the reason; a young one is not listed as old at all |

### Pick lists

| You see | It means | Do |
|---|---|---|
| `added the question vm_snapshot_picks to ...` (1.118.3) | the survey was there (another job made it, e.g. only the email question) but had no pick list question: the refresh added it after the survey's own questions - *Which snapshots to delete?* / *Which VMs to restart?*, multiple select, required | nothing; if the workflow's question has another Answer variable name, set `vm_pick_snapshot_question` / `vm_pick_reboot_question` to it instead (else the refresh adds a second one) |
| `NOT UPDATED ...: the question ... is a text question` | the question is not multiple choice | make it **Multiple choice (multiple select)** |
| `NOT UPDATED ...: no job template or workflow job template ... that the AAP user can see` | a typo in the name, or the AAP credential's user has no role on it | the name as AAP shows it; the **Admin** role on that template for the user |
| `2 templates are named ...` | a job template and a workflow share the name | `{template: "<its ID>", kind: workflow}` |
| `WARNING: the survey of ... is turned off` | the list was written, but nobody is asked | the workflow > Survey > switch it on |
| `SKIPPED ... - not a choice of the pick list` | a line that does not end with `[vCenter/VM...]` (typed by hand, or from an old list) | pick from the list |
| `SKIPPED ... - VMware Tools is not running in it` | a guest restart needs VMware Tools | pick it again with How = `hard` |
| `Refused: the approved plan is for a hard restart, this run says vm_power_mode guest` | the step after the approval got another answer than the plan | nothing was done: launch the workflow again |
| `None of the picks can be ... now` | everything picked is gone, held back or not allowed now (the reasons are listed) | nothing: the workflow stopped before its approval |

### ESXi security settings

| You see | It means | Do |
|---|---|---|
| `... the vCenter account lacks the privilege Host.Config.... on this host` | the vCenter role misses that privilege | add it to the role ("Before you start", step 2), on the hosts or their cluster |
| `lockdown strict is refused` | `esxi_security_lockdown: strict` | use `normal` |
| `No host matches (hosts: ...)` | a typo in `esxi_security_hosts` / `_clusters`, or `vmware_datacenter` | the names as the vSphere Client shows them |
| `X: the host has no such setting` | that advanced setting does not exist on this ESXi version | check the name (case matters), or remove it from `esxi_security_settings` |
| `lockdown exception users: ... - lockdown left disabled, so they are not locked out` | the exception users could not be added, so lockdown was not turned on (on purpose) | fix the cause (often a privilege, or an account the host does not know) and run again |
| `lockdown is strict: left as it is` | someone set strict on that host | nothing, or set it to normal in vCenter if strict was a mistake |
| A host is listed as **skipped** | it is not connected to vCenter | reconnect it; the next run sets it |
| The scanner (or another tool) cannot log in to a host any more | lockdown blocks direct logins | add its account to `esxi_security_lockdown_exception_users` and run again, or exempt the host |
| SSH is off again on a host you opened for support | the nightly run did its job | `esxi_security_exclude_hosts` while the case is open |
| The ESXi Shell stays on, and the report does not mention it | `esxi_security_shell: ""` is set somewhere (leave it as it is) | remove it: the default is `disabled` |
| Every night's email lists the same host as changed | something turns the setting back every day (a host profile, a script, a person) | find what it is: two tools fighting over one setting |

### Certificate renewal

| You see | It means | Do |
|---|---|---|
| `vCenter X refused to make the CSR (HTTP 403 ...)` | the account may read vCenter but not make its certificates | give it Certificate Management as a Global Permission, or add it to CAAdmins ("Before you start", step 2); or make that one CSR in the vSphere Client and attach it to the incident by hand |
| `vCenter X refused the login to its API (HTTP 401)` | the credential's user name (`name@domain`) or password | fix the VMware vCenter credential |
| `the vCenter account lacks the privilege Certificate.Manage` (an ESXi host's CSR) | the role misses Certificates > Manage certificates | add it to the role, on the hosts |
| `vCenter X has no certificate API` | vCenter older than 6.7 Update 2 | make the CSR in the vSphere Client and attach it to the incident by hand |
| `vCenter X did not make the CSR (HTTP 400: ...)` naming a field | vCenter wants a subject field the certificate does not have | set it in `vmware_cert_csr_fields` (the PKI sets the subject by its own rules anyway) |
| `the attachment was refused ... as a .txt file too` | the instance does not take `.csr` or `.txt` attachments | the CSR is in the incident's work note, to copy from there; the next run makes no other. To have them attached: allow `.csr` or `.txt` on the instance, or `cert_renew_attach_ext` |
| `no ServiceNow API credential: the CSR is made only with its ticket` | the template has no ServiceNow credential | attach it; or `vmware_cert_csr_without_servicenow: true` to have the CSRs printed |
| `vm_cert_warn_days: not a setting of this job` | a setting named like the other VMware jobs' (`vm_...`): it would be ignored, and the job would run at 30 days | the settings start with `vmware_cert_`: `vmware_cert_warn_days`, `vmware_cert_only` |
| The report says `within vmware_cert_warn_days (30)` though you set another number | a survey question for `vmware_cert_warn_days` (its answer, default 30, wins over the Variables box), or the name misspelt | change the survey's default, or the name |
| `vmware_cert_only (...) matches none of the vCenters and hosts read` | a typo, or a host of another vCenter | the names as the vSphere Client shows them; add the vCenter to `vmware_vcenters` |
| A host under **Not checked**, `not connected` | it is not connected to vCenter | reconnect it; the next run reads it |
| `CSR on the ticket already`, but the PKI lost the CSR | the incident has its CSR | close the incident: the next run opens a new one with a new CSR |
| An incident says to renew in vCenter (VMCA), but your hosts use your PKI's certificates | that host still has the certificate vCenter gave it | `vmware_cert_vmca_csr: true` makes a CSR for it, to replace it with one of your PKI |
| Test incidents still open | they were opened with the days raised | run with the real days and `servicenow_resolve_cleared: true`, or close them |

### Deploy from a ServiceNow ticket

Every message of the deploy, its workflow and the scheduled pickup, with what to do:
[VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md), *When something goes wrong*.

### Capacity planning

| You see | It means | Do |
|---|---|---|
| `not enough history` / `No trend: vCenter has fewer than 7 daily samples` | a new vCenter, or its statistics level or daily interval was changed | wait a week; check vCenter > Configure > General > Statistics: the 1-day interval enabled, level 1 or more |
| `vCenter's daily statistics interval is turned off: no history` | the 1-day interval is disabled | enable it (same place); usage now is still shown |
| A runway that jumps from run to run | the trend fit is poor: VMs were moved, snapshots deleted, a datastore grown | read the Trend fit column; use `vm_capacity_trend_days: 60` for a longer, steadier line |
| `cannot lose a host` | the cluster has as many hosts down (or in maintenance) as it plans to survive | bring hosts back; or set `vm_capacity_failover_hosts: 0` for a cluster that needs no failover |
| `No cluster matches ...` | a typo in `vm_capacity_clusters` | the cluster's name as the vSphere Client shows it |
| `ACT did not run: ...` (the report), `ACT did not estimate: ...` (the job's last line) | as for the alarms analysis (key, network, certificate, a reply cut off) | the ACT rows above |
| Math and GenAI differ a lot | ACT weighed something the line does not (a jump, a limit that comes first) | read ACT's reasoning; plan for the sooner of the two |

### VMs created report

| You see | It means | Do |
|---|---|---|
| *By* is `unknown` | vCenter no longer has the VM's creation event (it keeps them for a limited time), or the VM was created on a host directly | nothing: the VM still counts, by its creation date |
| *Ticket* is `-` for a VM the deploy built | its notes in vCenter were edited, so they no longer have the ticket's line (*"<ticket> - built <date>"*) | nothing for the count; the ticket's own notes say which VM it built |
| a VM restored from a backup is listed | a restore creates a new VM in vCenter | nothing: to vCenter it is new |
| `vm_created_days must be a number of days` | the setting is not a number | `vm_created_days: 7` |

### Health report

| You see | It means | Do |
|---|---|---|
| `vSphere HA is off` / `DRS is off` on a cluster that should not have them | your design | `vm_health_require_ha: false` / `vm_health_require_drs: false` on the template |
| `vCLS in retreat mode` | someone set `config.vcls.clusters.<id>.enabled` to `false` in vCenter's advanced settings (often for maintenance) and it was not set back | vCenter > Configure > Settings > Advanced Settings: set it to `true` when the work is done; DRS starts again |
| `vSphere HA agent: network isolated` / `network partitioned` | the host's management network cannot reach the other hosts (or its isolation address) | the host's management VLAN, uplinks and switch ports; then **Reconfigure for vSphere HA** on the host |
| `HA can survive 0 host failure(s) now` | the cluster is too full to restart a failed host's VMs | add capacity or move VMs: see the capacity planning report |
| HA agent `?` on every host | vCenter did not say (some versions or a limited account) | the HA state shows in the vSphere Client: cluster > Monitor > vSphere HA |
| `Could not read vCLS retreat mode` (blue) | the account may not read vCenter's advanced settings | nothing needed: retreat mode still raises vCenter's own alarm on the cluster |
| `vCenter ... has no datacenter named ...` | a typo in `vmware_datacenter` | the exact name, as the vSphere Client shows it |
| `Reading the health of datacenters, clusters and hosts from vCenter ... failed: ...` | something this job did not expect from your vCenter | send that line to the people who maintain this repository |
| *Network drops and errors*: `the last hour only: vCenter keeps no drop counts for the past day` | vCenter's 5-minute statistics are at level 1 (the default) | raise them to level 2 ([Network drops and errors](#network-drops-and-errors)), or leave it: each run then covers the hour before it |
| a VM with many **received** drops (`Dropped in`) | the guest does not empty its receive ring in time: busy, too few vCPU, an E1000 adapter, small rings | VMXNET3; larger rings in the guest (Linux `ethtool -G`, Windows the adapter's *Rx Ring* settings); more vCPU |
| a host with network **errors** | the physical side: NIC, cable, SFP, switch port | the switch port's own error counters; swap the cable or SFP |
| `the network drop and error counters: ...` | the account could not read that vCenter's statistics | the VMware vCenter credential's account needs a role on the inventory (Read-only) |

### Alarms report

| You see | It means | Do |
|---|---|---|
| `types: unknown object type(s) ...` | a typo in `vm_alarm_types` | use `vcenter`, `datacenter`, `cluster`, `host`, `datastore`, `vm`, `network` |
| `vCenter ... has no datacenter named ...` | a typo in `vmware_datacenter` | the exact name, as the vSphere Client shows it |
| An alarm the vSphere Client shows is missing | it is on a VM, datastore or network (not read by default), or in another datacenter | add its type to `vm_alarm_types` (e.g. `[vcenter, datacenter, cluster, host, vm]`); check `vmware_datacenter` |
| No events at all, or fewer than in the vSphere Client | `vm_alarm_hours: 0`, or the account sees only part of the inventory (vCenter shows an account only the events of what it can see) | give the role at the top of the vCenter inventory, with Propagate to children |
| `Only the newest 5000 events were read` | a busy vCenter | lower `vm_alarm_hours`, or raise `vm_alarm_max_events` |
| `Only the newest 2000 alarm changes were read` | an alarm that flaps (on, off, on ...) all day | find it in *Alarms that fired* (the highest counts) and fix its cause; or raise `vm_alarm_max_alarm_changes` |
| `Only the first 200 are shown` | a long table | the job's **Artifacts** (`vm_alarms`) have all of them; or raise `vm_alarm_max_rows` |
| The job shows **failed** with `critical alarm(s) ... host(s) not connected` | `vm_alarm_fail: true` is set | expected (for a workflow); remove it for a report only |
| `Reading alarms and events from vCenter ... failed: ...` | something this job did not expect from your vCenter | send that line to the people who maintain this repository |

### Alarms ACT analysis

| You see | It means | Do |
|---|---|---|
| `nothing to analyze`, and no email | nothing is wrong: no alarm, no problem in the window | nothing. `vm_alarm_act_email_if_none: true` sends an email anyway |
| `A dry run (Check): ACT was not called` | the job ran as Check | launch it with Job type Run |
| `This job has no API key for provider genai: attach ...` | no **ACT model key** credential on the template, or its GenAI field is empty | add the credential (with the key for your provider) to the template |
| `This AAP node cannot reach the model at ... (... timed out / Connection refused / Name or service not known ...)` | a firewall, DNS or a missing proxy between the AAP node and the model | ask for HTTPS (443) from the AAP node to that address, or set your proxy: `site_act_env: {HTTPS_PROXY: "http://proxy.yoursite.mil:8080"}` in `all.yml` |
| `... Its certificate is not trusted: set site_act_ca ...` | the execution environment does not trust the model's certificate authority | put that CA certificate at `playbooks/files/ca/model-ca.pem`, `site_act_ca: "{{ playbook_dir }}/files/ca/model-ca.pem"` in `all.yml`, and `playbooks/files/ca/` in `.site-local` |
| `ACT failed: ...` with `401` or `Unauthorized` | the key is wrong or expired | a new key in the credential |
| `ACT failed: ...` with `429` or `Too Many Requests` | the key's quota per minute | run it less often, or lower `vm_alarm_act_max_items` |
| `model turn exceeded the 600s total timeout` (older releases: `90s`, `300s`), often `after a transient provider failure` | the model (or the provider, retrying after an error) took longer than ACT allows for one answer: `site_act_model_timeout`, 600 s | run it again (a provider hiccup passes); `site_act_model_timeout: 900` in `all.yml` (keep `site_act_timeout` above it); fewer items (`vm_alarm_act_max_items: 20`); or a faster model |
| `ACT failed: ... the reply was cut off after N bytes ... (after 4 attempts)` (before 0.17.1: `ACT failed: crash: IncompleteRead: IncompleteRead(N bytes read)`) | the model's answer was cut off on its way back: the gateway or a proxy closed the connection partway through it. Since 0.17.1 (ACT 0.6.25) ACT asks again, so this means every attempt was cut | run it again (a dropped connection passes); if it keeps failing at about the same size, the answer is too long for something on the way: fewer items (`vm_capacity_act_max_items: 10`, `vm_alarm_act_max_items: 10`); tell the network team the size and how long it took |
| `ACT produced no result (it timed out after 1200s ...)` | a slow model, or a lot of evidence | `site_act_timeout: 1800`, or `vm_alarm_act_max_items: 20` |
| `ACT's answer is below as text` | the model did not use the table format | the answer is still in the email. Run it again, or try another model (`site_act_models`) |
| `The 'file' lookup had an issue accessing the file 'files/ocsp/...'` (0.31.0), or an OCSP row `not found in the project: files/ocsp/...` | the certificate is not in the project AAP synced: the repository's `.gitignore` leaves out `*.crt` / `*.pem` (before 0.31.1 also in `playbooks/files/ocsp/`), so it was never committed - VS Code shows such files greyed out | `git add -f playbooks/files/ocsp/*.crt`, commit, push, sync the project; or add `!playbooks/files/ocsp/*.crt` to `.gitignore` |
| A row says `ACT gave no answer for this one` | the model skipped that problem | run it again; fewer problems (`vm_alarm_act_max_items`) help a small model |
| The analysis works with a few problems, not with more (cut off, timed out, or no readable answer) | one answer about many problems is too long for the gateway, a proxy, or the model's time | `site_act_batch` (5) asks every ACT job 5 items at a time (the alarms since 0.31.1, capacity planning and log analysis since 0.32.0); `site_act_batch: 3` if 5 still fails, or the job's own `vm_alarm_act_batch` / `vm_capacity_act_batch` |
| `ACT did not analyze every problem: P6-P10 not analyzed: ...` | one batch failed, the others were analyzed (the report has them) | the reason after it, as in the rows above; run it again |
| The job is red, but the email came | ACT could not run; the email lists the problems and says why | fix what the email says, then run it again |

**Test the way to the model by hand**, from the AAP server (the execution environment uses the
same network):

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://api.genai.mil/v1/chat/completions
```

Any number (401, 404, 405) means the way is open. `Could not resolve host`, a timeout, or
`SSL certificate problem` is the problem the job reports.

## Limits

- **Change VLAN between a standard and a distributed switch.** Moving an adapter from a standard
  switch port group to a distributed one, or back, fails inside the `vmware.vmware` collection
  (2.11); the job says so and changes nothing. Do that one in vCenter. Moves between port groups
  of the same kind of switch work.
- The guest keeps its IP settings after a VLAN change. A new VLAN usually needs new ones.
- `vm_names` are exact VM names. To act on many VMs, list them.
- The pick lists: see "Pick lists" > Limits.
- Tested against vcsim, VMware's vCenter simulator (`tests/vmware/run_vmware_test.sh`), not against
  a real vCenter. Run each job once as **Check**, then on a test VM, before you use it on real
  servers. The simulator raises no alarms: the alarms report's alarm handling is tested with
  recorded data (`tests/test_filters.py`, `tests/test_vmware_modules.py`). The ACT analysis is
  tested with the real ACT against a scripted model (`tests/test_alarm_act_contract.py`), not a
  real one.
