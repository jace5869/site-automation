# PDFs

Printable versions of the guides, for reading offline or handing out. The markdown files in
`docs/` (and in ACT-Linux for the ACT guides) are the source of truth. The PDFs are rebuilt from
them at each release. Copy YAML from the repository files, not from a PDF: PDF copy can change
spaces.

| PDF | For | Built from |
|---|---|---|
| [Site-Automation-Ops-Runbooks-Guide.pdf](../../guides/Site-Automation-Ops-Runbooks-Guide.pdf) | **Start here.** Setting up the runbooks in AAP, step by step: health checks, troubleshooting, ServiceNow (with a test ticket) and the ticket insights report with its trends (the report database), POA&M, patching, using your existing AAP inventory, workflows and schedules (and how ACT fits one), dry runs, adding ACT later (and picking its provider), Windows servers, VMware jobs (vCenter, with the pick lists; the VM deploy has its own guide, below), the VM outage watch, asking vCenter a question in plain words, the site portal (the reports, the actions, the approvals), log analysis with ACT, the NetApp ONTAP health report, the Java4Shell check (Keycloak), the STIG drift report, the network performance report, network device certificates and configurations, the mail relay whitelist, the certificate inventory, certificate renewal through the PKI's catalog item and installing the issued certificate from its request (Linux and Windows, with an approval), emailed (formatted) reports and the report website (on a Windows server over WinRM, a folder or an upload), the MariaDB / MySQL check, the Active Directory health report and account lockout, the Horizon 8 (VDI) jobs | `docs/START_HERE.md`, `SETUP_AAP.md`, `USING_YOUR_AAP_INVENTORY.md`, `LINUX_SW_INVENTORY.md`, `TEMPLATE_AUDIT.md`, `SERVICENOW_SETUP.md`, `SERVICENOW_INSIGHTS.md`, `REPORT_DATABASE.md`, `WORKFLOWS_AND_SCHEDULES.md`, `DRY_RUNS.md`, `RUNBOOKS.md`, `ADDING_ACT.md`, `WINDOWS.md`, `VMWARE.md`, `VM_OUTAGE_WATCH.md`, `VM_ASK.md`, `VMWARE_ASK.md`, `SITE_PORTAL.md`, `LOG_ANALYSIS.md`, `NETAPP.md`, `JAVA4SHELL.md`, `NETWORK_CERTS.md`, `STIG_DRIFT.md`, `NETWORK_PERF.md`, `NETWORK_CONFIG.md`, `MAIL_RELAY.md`, `CERT_INVENTORY.md`, `CERT_RENEWAL_CATALOG.md`, `CERT_INSTALL.md`, `EMAIL_REPORTS.md`, `WEB_REPORTS.md`, `SECRETS.md`, `APPROVED_COMMANDS.md`, `MARIADB.md`, `ACTIVE_DIRECTORY.md`, `HORIZON.md`, `aap/credential_types/` |
| [Site-Automation-VI-for-Beginners.pdf](../../guides/Site-Automation-VI-for-Beginners.pdf) | **VI for beginners (1.189.0).** For someone new to VMware and NetApp: the words, how to read the VI & NetApp page, the five-minute morning check, what to do for each problem | `docs/VI_FOR_BEGINNERS.md` |
| [Site-Automation-VI-Monitoring-SOP.pdf](../../guides/Site-Automation-VI-Monitoring-SOP.pdf) | **SOP: monitoring VMware and NetApp (1.189.0).** The daily check, what each gauge and state means, who must agree to what, the ticket, escalation, handover, and a weekly record sheet to print. Chapter 1 has blanks for your site's names and times | `docs/VI_MONITORING_SOP.md` |
| [Site-Automation-Settings-Reference.pdf](../../guides/Site-Automation-Settings-Reference.pdf) | **Read next to the setup guide.** Every setting of every job: its default, what it does, where to put it and which place wins | `docs/VARIABLES.md`, `docs/VARIABLES_REFERENCE.md` (generated from `roles/*/defaults/main.yml`) |
| [Site-Automation-VM-Deploy-Guide.pdf](../../guides/Site-Automation-VM-Deploy-Guide.pdf) | **The VM deploy job, complete.** What it does and the standard setup to start with; setting it up in AAP step by step (the execution environment, the vCenter role and its privileges, the credentials, the settings finder, the job template and its survey, the first runs, the approval workflow, the scheduled pickup, the server's service and its AAP inventory, launching from AAP's API); how a run works (which ticket number to launch with, what closes the task and what never closes the change, where the notes go, several VMs, a run again); what the requester writes; where the VM goes; ready-made configurations; every message with what to do; where the logic lives - and every `vm_deploy_*` setting with its default, its whole comment, an example and when to set it | `docs/VM_DEPLOY_GUIDE.md`, `roles/vmware_vm/defaults/main.yml`, `docs/vm_deploy_examples.yml` |
| [Site-Automation-EE-Guide.pdf](../../guides/Site-Automation-EE-Guide.pdf) | **Execution environments, step by step.** Three EEs, each built on your base EE (`base-ee:1.0`): Windows, AD and SQL; Network (Cisco and Palo Alto); and the all-in-one for every site-automation job - the build machine, your hub and its token, your CAs, building each with ansible-builder, checking it (`ee-check`), adding it to AAP, a first job, AD as an inventory, keeping them up to date, troubleshooting - with the build files | `docs/EXECUTION_ENVIRONMENT.md`, `ee/` |
| [Site-Automation-How-It-Fits-Together.pdf](../../guides/Site-Automation-How-It-Fits-Together.pdf) | **Read with the setup guide.** How the pieces fit: code, inventory, credentials, surveys; how a setting travels from its YAML default to a host; groups (a host in several); updating the repository at work safely. Appendix: your settings files | `docs/HOW_IT_FITS_TOGETHER.md`, `playbooks/group_vars/` |
| [Site-Automation-Report-Share-Guide.pdf](../../guides/Site-Automation-Report-Share-Guide.pdf) | **The reports on a file share (SMB).** Every report job's page written straight onto a Windows file share, no mount: the folder and its permissions, the service account, the execution environment, the network path, the credential, the settings, a test, your reports page, and what each message means | `docs/REPORT_SHARE.md` |
| [Site-Automation-ESXi-Cert-SSH-Guide.pdf](../../guides/Site-Automation-ESXi-Cert-SSH-Guide.pdf) | **ESXi certificates over SSH (1.157.0).** The CSR made on the host with its own openssl (ESXi 8.0 U3's API ignores the SAN list), the CSRs and the zip on the share, the PKI's certificates matched by public key and installed after an approval, the put-back on a failure; where the key waits and why it survives a reboot; every `SA-VMCERT-25`..`-32` code | `docs/VMWARE.md`, the section *ESXi certificates over SSH* (`build_esxi_ssh_cert.py`) |
| [Site-Automation-AAP-Keycloak-Guide.pdf](../../guides/Site-Automation-AAP-Keycloak-Guide.pdf) | **AAP with Keycloak (CAC) login.** Containerized AAP behind STIG Manager's nginx with a Keycloak realm of its own, Active Directory users, login maps, tests, rollback and air-gapped setup | `docs/AAP_KEYCLOAK.md` |
| [Site-Automation-AAP-Backup-Restore-Guide.pdf](../../guides/Site-Automation-AAP-Backup-Restore-Guide.pdf) | **AAP 2.7 air-gap restore runbook (1.143.0).** Printable offline operator procedure for the classified side: verify carry-over bundle checksums, install matching AAP 2.7 installer on a different hostname, restore, load custom EEs and collections, add the class-side execution node, sync `site-automation`, run setup jobs, variables to change on the new site, and deploy Site portal on the separate STIG Manager host | `docs/AAP_BACKUP_RESTORE_RUNBOOK.md` |
| [Site-Automation-ServiceNow-Clone-Access-Guide.pdf](../../guides/Site-Automation-ServiceNow-Clone-Access-Guide.pdf) | **ServiceNow clone access guide.** Step-by-step setup of `svc_aap` on Linux (SSH key, locked-down `/etc/sudoers.d/svc_aap`, shared NFS backup ACLs) and MariaDB 10.6 (least-privilege PROD and DEV grants with escaped underscores, AAP custom credentials, `set up access` and `check access` jobs, optional remote TLS and `unix_socket` notes, troubleshooting) | `docs/SERVICENOW_CLONE_ACCESS.md` |
| [Site-Automation-Airgap-Portal-Quickstart.pdf](../../guides/Site-Automation-Airgap-Portal-Quickstart.pdf) | **Air-gap quick start (1.159.1).** The report database and the site portal on an air-gapped STIG Manager server: the images (MySQL 8.4, MySQL 8.0 or MariaDB 10.5+, and the EE), `tools/report-db-setup.sh`, the AAP side, check and deploy, nginx Way A or Way C, the steps table | `docs/AIRGAP_PORTAL_QUICKSTART.md` |
| [Site-Automation-New-Site-Checklist.pdf](../../guides/Site-Automation-New-Site-Checklist.pdf) | **New site checklist — Site portal (1.143.0).** One-page printable air-gap server-room sign-off sheet covering preflight, AAP/AD setup, read-only check first, 3-way proxy deploy (A/B/C), live verification, and manual Way A rollback command | `docs/SITE_PORTAL.md` |
| [Service-Watch-Demo-AAP-ACT.pdf](../../guides/Service-Watch-Demo-AAP-ACT.pdf) | The service-watch demo: stop `nginx`/`stigman`, ACT finds the root cause, approve the fix | `docs/SERVICE_WATCH_DEMO.md` |
| [ACT-Automated-Triage-Guide.pdf](../../guides/ACT-Automated-Triage-Guide.pdf) | What ACT is, how it works, setup, examples, AAP integration (ACT version: see the PDF's first page) | ACT-Linux docs |
| [ACT-AAP-2.7-Runbook.pdf](../../guides/ACT-AAP-2.7-Runbook.pdf) | ACT's own playbooks on AAP 2.7, step by step | ACT-Linux `docs/AAP_2.7_RUNBOOK.md` |
| [ACT-5Ws-Leadership-Brief.pdf](../../guides/ACT-5Ws-Leadership-Brief.pdf) | Leadership brief: ACT with AAP (who, what, when, where, why) | - |
| [ACT-5Ws-Standalone-Brief.pdf](../../guides/ACT-5Ws-Standalone-Brief.pdf) | Leadership brief: ACT on its own | - |

**Versions.** The PDFs are rebuilt with every release (site-automation 1.189.1, ACT 0.7.2) and share one look. The
ACT PDFs say GenAI.mil only (Ask Sage is retired for now).

The PDFs carry no classification or distribution markings. Add the ones your site requires
before you distribute them.

## Your logo on them

The PDFs (in `guides/` at the top of the repository) carry no logo. To put your site's logo on the cover (the 5W's briefs: in their band) and at
the top of every page, build them again (see below) with `SITE_PDF_LOGO` set to the logo: a PNG with a
transparent background, or a JPEG. The report logo works (`playbooks/files/report_logo.png`); a copy 300 px tall
or more prints sharper. Keep the copies with your logo in your own repository or on a share - never in the public
repository.

```bash
cd docs/pdf
SITE_PDF_LOGO=../../playbooks/files/report_logo.png python3 build_ops_guide.py
# all of them (the runbook needs ACT_LINUX_DIR, below):
export SITE_PDF_LOGO=../../playbooks/files/report_logo.png
for b in "ops_guide Site-Automation-Ops-Runbooks-Guide" "how_it_fits Site-Automation-How-It-Fits-Together" \
         "service_watch Service-Watch-Demo-AAP-ACT" "settings_reference Site-Automation-Settings-Reference" \
         "vm_deploy_guide Site-Automation-VM-Deploy-Guide" "ee_guide Site-Automation-EE-Guide" \
         "report_share Site-Automation-Report-Share-Guide" "vi_beginners Site-Automation-VI-for-Beginners" "vi_sop Site-Automation-VI-Monitoring-SOP" "aap_keycloak Site-Automation-AAP-Keycloak-Guide" \
         "aap_backup_restore Site-Automation-AAP-Backup-Restore-Guide" \
         "servicenow_clone_access Site-Automation-ServiceNow-Clone-Access-Guide" \
         "airgap_portal_quickstart Site-Automation-Airgap-Portal-Quickstart" \
         "guide ACT-Automated-Triage-Guide" "runbook ACT-AAP-2.7-Runbook" \
         "5ws ACT-5Ws-Leadership-Brief" "5ws_act ACT-5Ws-Standalone-Brief"; do
  set -- $b; python3 build_$1.py
done
```

```powershell
cd docs\pdf
$env:SITE_PDF_LOGO = '..\..\playbooks\files\report_logo.png'
python build_ops_guide.py
```

## Rebuilding them

Each script writes its PDF to `guides/` at the top of the repository (1.131.0; a path given as its argument goes there
instead).

The scripts that draw the PDFs are in this folder (`build_*.py`, with `actpdf.py` for the shared
parts and `sapdf.py` for the look of all of them). They need Python 3, the
`reportlab` package and the **Noto Sans** and **Noto Sans Mono**
fonts (Fedora/RHEL: `dnf install google-noto-sans-fonts google-noto-sans-mono-fonts`; elsewhere set
`NOTO_FONT_DIR` to the folder that holds `NotoSans-Regular.ttf`). They need no network.

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install reportlab
cd docs/pdf
python3 build_ops_guide.py   # the setup guide
python3 build_how_it_fits.py
python3 build_service_watch.py
python3 build_settings_reference.py
python3 build_vm_deploy_guide.py
python3 build_ee_guide.py
python3 build_report_share.py
python3 build_aap_keycloak.py
python3 build_aap_backup_restore.py
python3 build_servicenow_clone_access.py
python3 build_airgap_portal_quickstart.py
python3 build_guide.py
ACT_LINUX_DIR=/opt/ACT python3 build_runbook.py
python3 build_5ws.py
python3 build_5ws_act.py
```

The site-automation PDFs find the repository from where the script sits (or from
`SITE_AUTOMATION_DIR`). The ACT ones (`build_guide.py`, `build_5ws*.py`) hold their text in the
script; `build_runbook.py` reads `docs/AAP_2.7_RUNBOOK.md` from an ACT-Linux checkout: set
`ACT_LINUX_DIR` to it (default `/opt/ACT`). The version on a cover
(`SA_VERSION` and `VERSION` in `actpdf.py`) is edited by hand at each
release. To check a PDF: open it, look at the contents page and at any page with a table or code.

## Workflow diagrams

Draw a workflow in a doc top to bottom, in a block marked `workflow`. It reads as text on screen and
the setup guide draws it as boxes and arrows (green on success, red on fail, blue always):

```workflow
[Certificate install - check]  on a schedule
   +-- Run always -->  [ServiceNow tickets]
   |  Run on fail
   v
[Approval]  "Install these?"
   |  Run on success
   v
[Certificate install - approved]
```

A step is `[the job template's name]`, then two spaces and what to answer (`;` between lines). A
branch to the right, `+-- link -->  [step]`, comes straight after its step (one per step). A blank
line starts another chain: two or three of them are drawn side by side. Keep every line within 88
characters (`tests/test_docs.py` checks it), so nothing wraps in the PDF or scrolls on a screen.
A block the PDF cannot draw is printed as the text it is.
