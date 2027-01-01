#!/usr/bin/env python3
"""Write aap/extra_vars/<playbook>.yml: for each job template, the settings its playbook reads, ready
to copy into the template's Variables box. Every setting is there switched off (# in front), with its
default and what it does; a few templates start with the lines you must fill in.

    python scripts/gen_template_vars.py            # rewrite the files
    python scripts/gen_template_vars.py --check    # exit 1 when a file is out of date (CI)

Which settings a playbook reads is found by following its include_role / include_tasks / roles:
from the playbook through the role task files (and the roles' templates), and keeping every setting
of any roles/*/defaults/main.yml named there. Standard library only.
"""
import glob
import os
import re
import sys
import textwrap

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_variable_reference as ref  # noqa: E402

ROOT = ref.ROOT
OUT = os.path.join(ROOT, "aap", "extra_vars")
WIDTH = 100
SHARED = ("site_email", "site_act", "site_findings")   # usually set once, in all.yml
LINUX_CHECKS = "check_*"
WIN_CHECKS = "win_check_*"

# playbook -> the job template's name in the docs, its credentials, the check roles it may run
# (run_check.yml picks them by name at run time), and the lines to fill in first
TEMPLATES = {
    "site_exclude.yml": ("AAP jobs - leave hosts out (site_exclude_hosts)", "none", "", """\
## Not a job template: the first play of every playbook that runs on hosts (README, "Leave hosts out of every job").
## Set these in all.yml, for every job:
# site_exclude_hosts: [web02, "*.lab.example.mil"]
# site_exclude_groups: [retired]
"""),
    "workflow_dry_run.yml": ("Workflow dry run - the guard (1.107.0)", "none", "", """\
## A dry-run template runs as Check only. The imported guard refuses Run.
## Every step after an approval must use a Run template. AAP - set up job templates checks this when it builds or
## checks the workflow. It sets this variable on the dry-run template:
# site_dry_run_only: true
"""),
    "act_triage_finding.yml": ("ACT - triage finding", "Machine (Machine (Windows) on the Windows template), ACT model key, Red Hat Ansible Automation Platform", "", """\
## Workflow 44 (the site portal's "Ask ACT"): two templates of this playbook. Prompt on launch: Variables and Limit.
## The portal sends target, report_job, finding_id and portal_requested_by; the playbook checks them again.
# portal_triage_os: windows        # on the Windows template only (event-log findings); linux (the default) = fapolicyd
"""),
    "lvm_layout.yml": ("Linux - volume layout check", "Machine, Red Hat Ansible Automation Platform", "", """\
## One Linux host (target and Limit). Read only. Workflow 54 also supplies its volume selection.
## The portal supplies report_job and finding_id together when opened from a finding.
"""),
    "lvm_grow.yml": ("Linux - grow volume", "Machine", "", """\
## Workflow 54 only, after approval. target and Limit name one host. lvm_mount comes from the check.
## lvm_grow_gib is a whole number of GiB to add (0 takes all available extents).
"""),
    "disk_cleanup_plan.yml": ("Disk - plan a clean up", "Machine, Red Hat Ansible Automation Platform", "", """\
## Workflow 49 (the site portal's "Clean up"), step 1 - read only. Prompt on launch: Variables and Limit.
## The portal sends target, report_job, finding_id and portal_requested_by; the playbook checks them again.
"""),
    "disk_cleanup.yml": ("Disk - clean up one mount", "Machine, Red Hat Ansible Automation Platform", "", """\
## Workflow 49 (the site portal's "Clean up"), the last step, after the approval. Prompt on launch: Variables and Limit.
## It carries out the plan of the workflow's own first step for this host and mount, then reads the mount again.
"""),
    "service_restart.yml": ("Service - restart", "Machine (Machine (Windows) on the Windows templates), Red Hat Ansible Automation Platform", "", """\
## Workflow 50 (the site portal's "Restart"): four templates of this playbook - look and restart, each for Linux and Windows.
## Prompt on launch: Variables and Limit. Set on each template: portal_service_phase (look or restart) and portal_service_os.
# portal_service_phase: look       # look = status and log lines (read only); restart = the restart, then its state 30 s later
# portal_service_os: windows       # on the Windows templates; linux (the default)
"""),
    "fapolicyd_allow.yml": ("fapolicyd - allow this", "Machine, Red Hat Ansible Automation Platform", "", """\
## Workflow 51 (the site portal's "Allow this"): two templates of this playbook, check and approved. Prompt on launch: Variables and Limit.
# portal_fapolicyd_phase: approved   # on the approved template only; check (the default) reads and hands the one line on
"""),
    "disk_space_request.yml": ("Disk - space request", "Machine, Red Hat Ansible Automation Platform", "", """\
## The site portal's "Space request": read only, no approval. It writes a request text and sends nothing. Prompt on launch: Variables and Limit.
"""),
    "portal_open_ticket.yml": ("Site portal - open ticket", "Red Hat Ansible Automation Platform (the ServiceNow API credential only for portal_ticket_mode: live)", "", """\
## The site portal's "Ticket (dry run)" / "Open ticket": no approval. It runs on the AAP side and connects to no host. Prompt on launch: Variables and Limit.
## portal_ticket_mode: dry_run (the default) builds the incident and sends NOTHING; off = no button; live = opens it (needs the ServiceNow API credential).
# portal_ticket_mode: dry_run
"""),
    "stig_finding_recheck.yml": ("STIG - recheck one finding", "Machine, STIG Manager API, Red Hat Ansible Automation Platform", "check_stig", """\
## Workflows 46, 47 and 48 (the site portal): Prompt on launch for Variables and Limit. The portal sends target,
## report_job, finding_id and portal_requested_by; the STIG settings are the drift report's (check_stig_*).
"""),
    "win_stig_finding_recheck.yml": ("Windows STIG - recheck one finding", "Machine (Windows), STIG Manager API, Red Hat Ansible Automation Platform", "win_check_stig", """\
## Workflow 46 (the site portal): Prompt on launch for Variables and Limit.
"""),
    "stig_fix_rule.yml": ("STIG - fix one rule", "Machine, ACT model key, STIG Manager API, Red Hat Ansible Automation Platform", "", """\
## Workflow 47's first step (the site portal's "Fix rule"): Prompt on launch for Variables and Limit. Reads only.
# portal_stig_fix_cats: ["CAT II", "CAT III"]
"""),
    "stig_fix_apply.yml": ("STIG - fix one rule - apply", "Machine, Red Hat Ansible Automation Platform", "", """\
## Workflow 47's step after the approval: runs exactly the approved commands. Prompt on launch for Variables and Limit.
"""),
    "aap_email_question.yml": ("AAP - report email question", "Red Hat Ansible Automation Platform", "", """\
## Run it with Check first: it then only reads, and lists the templates and workflows it would change
# aap_email_question_project: "Site automation"   # only the templates of your project (its name in AAP)
"""),
    "aap_health_check.yml": ("AAP - health check", "Machine (logs in as the AAP account, with sudo), Red Hat Ansible Automation Platform", "", """\
## Read-only. The inventory with your AAP host: it runs on the group aap_hosts, or set target (or a Limit) to its name
# target: aap01.yoursite.mil
# aap_health_focus_inventories: [8]                # these inventories always reported (db and api)
# aap_url: https://aap01.yoursite.mil              # when the gateway refuses https://localhost
"""),
    "aap_backup.yml": ("AAP - backup", "Machine (with sudo); Red Hat Ansible Automation Platform (optional: pre-backup active-job check)", "", """\
## Serialized (Concurrent jobs off). Runs on the single AAP host (group aap_hosts, or target/Limit) as non-root ansible.
## Put aap_backup_path and aap_installer_dir in playbooks/group_vars/all.yml; on self-hosted AAP, default refuse runs
## preflight and prints the exact CLI command (SA-AAPBK-17) without stopping AAP. Run the printed CLI on the AAP host.
# target: aap01.corp.example.mil
"""),
    "aap_backup_targets.yml": ("AAP - list backup targets", "Machine (with sudo)", "", """\
## Read-only on the AAP host (group aap_hosts, or target/Limit): scans mounts, prints free space, marks mounts >= estimate.
## Never selects or writes a destination; pick one mount and set aap_backup_path in playbooks/group_vars/all.yml.
# target: aap01.corp.example.mil
"""),
    "aap_backup_bundle.yml": ("AAP - bundle for air-gap", "Machine (with sudo)", "", """\
## Serialized (Concurrent jobs off). Runs on the AAP host (group aap_hosts, or target/Limit) as non-root ansible.
## Verifies a completed backup manifest and packages backup + inventory + SAME installer + custom EEs + collections + PDF.
# target: aap01.corp.example.mil
"""),
    "aap_backup_timer.yml": ("AAP - host-side backup timer (shell-only, not a job template)", "none", "", """\
## Not a job template: run ONLY from the shell on the AAP host as ansible (never runs from inside an AAP job; SA-AAPBK-16).
## Prerequisite: sudo loginctl enable-linger ansible
## Enable:  ansible-playbook -i localhost, -c local -e target=localhost -e aap_backup_timer_enabled=true playbooks/aap_backup_timer.yml
## Disable: ansible-playbook -i localhost, -c local -e target=localhost -e aap_backup_timer_enabled=false playbooks/aap_backup_timer.yml
"""),
    "aap_workflow_gates.yml": ("AAP - add workflow gates", "Red Hat Ansible Automation Platform (Admin on the workflows)", "", """\
## Step 103: the gate into the workflows you built by hand (docs/WORKFLOWS_AND_SCHEDULES.md, "The gate"). Run it with
## Check first. The gate template, made only if AAP has none: its project and inventory
aap_gates_project: Site automation
aap_gates_inventory: Site hosts
## Only these workflows (names, ids or patterns; [] = every workflow)
# aap_gates_workflows: ["Linux - fapolicyd*", "STIG Manager*"]
## A check of your own: its playbook and the plan it hands on (set_stats)
# aap_gates_checks: {our_check.yml: our_check_plan}
"""),
    "aap_portal_setup.yml": ("AAP - set up portal actions", "Red Hat Ansible Automation Platform (Admin on the organization)", "", """\
## Run it with Check first: it then only reads, and lists field by field what it would make or change. It never deletes.
## Your site-automation project in AAP, and the inventory the templates run on
portal_setup_project: Site automation
portal_setup_inventories: {default: Site hosts, windows: Windows hosts}
## The AAP credential of each kind roles/site_portal_stack/files/workflows.yml names (a kind left out: its template is skipped)
portal_setup_credentials:
  machine: Linux machine
  machine_windows: Windows machine
  aap: AAP reader
  act_model_key: ACT model key
  stigman_api: STIG Manager API
  stigman_api_writer: STIG Manager API - writer
  windows_share: Checklist share
## The site portal's AAP account: Execute on these, Approve on the workflows with an approval node
portal_setup_portal_user: svc_site_portal
"""),
    "aap_templates_setup.yml": ("AAP - set up job templates", "Red Hat Ansible Automation Platform (Admin on the organization)", "", """\
## Run it with Check first: it then only reads, and lists every template it would make, fix or label. It never deletes.
## The inventory a template is made with, and your site-automation project in AAP
aap_templates_inventory: Site hosts
## Optional separate inventory for new and existing Windows templates
# aap_templates_inventory_windows: Windows hosts
# aap_templates_inventory_windows_organization: ""  # defaults to the templates' organization
# aap_templates_portal_user: "<portal account>"     # for the inventory read check when portal_setup_portal_user is undefined
# aap_templates_project: site-automation
## Your credential of each kind the catalog (aap/job_templates.yml) names; a template needing a kind not here is skipped
aap_templates_credentials:
  machine: Linux machine
  machine_windows: Windows machine
  aap: AAP reader
  stigman_api: STIG Manager API
  # servicenow_api_writer: ServiceNow API - writer  # ServiceNow - demand publish
  # aria_operations: Aria Operations           # VM - import Aria history (read-only inventory and statistics)
  # report_db: Report database                  # the report jobs' (writes their tables)
  # ldap_bind: LDAP Bind Account                # Site portal - refresh LDAP login
  # act_model_key: ACT model key                # Site portal - refresh ACT key
  # report_db_reader: Report database (reader)  # 1.101.2: the read-only account report_reader, for the portal's deploy
  # ontap: NetApp ONTAP read-only               # the NetApp reports and the volume list
  # ontap_write: NetApp ONTAP write             # 1.123.0: NetApp - expand a volume (an account that may grow volumes and LUNs)
  # idm_join: IdM join                         # IdM inventory type, separate account with host write rights
  # solarwinds_manage: SolarWinds manage nodes  # Windows - schedule a restart: unmanage the node (an account that may manage nodes)
## The execution environment of each kind (all, windows, network); a kind left out: the project's
# aap_templates_ee: {all: "All-in-one EE", windows: "Windows EE", network: "Network EE"}
## Only some templates (* and ?, any case)
# aap_templates_only: ["STIG*", "Health check", "Troubleshoot"]
## Bring the templates that differ right (only the fields this job sets)
# aap_templates_overwrite: true
## Make the catalog's name too when your own template runs that playbook (for a workflow that names it)
# aap_templates_create_alias: true
## The site portal's labels, so it finds the templates: portal-actions or all
# aap_templates_label_portal: portal-actions
## Set cert_request_teams in inventory to populate the three certificate request surveys.
"""),
    "aap_credentials_setup.yml": ("AAP - set up credentials", "Red Hat Ansible Automation Platform (Admin on the organization)", "", """\
## Run it with Check first: it then only reads, and lists what it would rename, attach or take off. It never deletes a
## credential and never reads a secret. A name that matches nothing or more than one, or a clash, changes nothing at all.
## Rename: {old name: new name}
aap_credential_renames:
  "Report website": "Report website - nginx"
## Attach to job templates: {credential: [template, ...]}
aap_credential_attach:
  "AAP - site portal": ["Site portal - deploy"]
## Take off job templates: {credential: [template, ...]}
# aap_credential_detach: {"Old credential": ["A template"]}
## A name in two organizations: name the one to look in
# aap_credential_organization: Default
## A template with a credential of the same type already: true = take that one off, attach the new one
# aap_credential_replace_same_type: true
"""),
    "aap_inventory_move.yml": ("AAP - move templates to another inventory", "Red Hat Ansible Automation Platform (Admin on the organization)", "", """\
## Run it with Check first: it then only reads, and lists every job template, workflow, workflow node and schedule it
## would move, with a total. Only the inventory changes; names are exact; an inventory not found changes nothing.
aap_inventory_replace:
  - {from: "rhel-hosts-old", to: "linux-hosts-idm"}
## The organization the inventories, templates and workflows are in
# aap_inventory_replace_organization: Default
## Only some templates and workflows (* and ?, any case); a node goes with its workflow, a schedule with its template
# aap_inventory_replace_only: ["Patch*", "Health check"]
## More moves than this stop the job before any write
# aap_inventory_replace_max: 100
"""),
    "aap_template_audit.yml": ("AAP - template variables audit", "Red Hat Ansible Automation Platform (Organization Auditor is enough)", "", """\
## Read-only: which settings in the templates' Variables belong somewhere else; a secret is named, never shown
# aap_template_audit_project: "Site automation"   # only your project's job templates (workflows are all read)
# report_email_to: [ops@yoursite.mil]
"""),
    "aap_eda_setup.yml": ("AAP - set up Event-Driven Ansible", "Red Hat Ansible Automation Platform", "", """\
## Check first. Existing EDA credential names only. VM deployment guide, optional webhook.
aap_eda_organization: SITEA
aap_eda_de_image: registry.corp.example.mil/ansible/de-supported:2.7
aap_eda_controller_credential: "VM pickup only"
aap_eda_stream_credential: "ServiceNow VM requests"
# aap_eda_git_credential: "Site Git"
# aap_eda_registry_credential: "Enclave registry"
# aap_eda_tables: [incident]
# aap_eda_activation_enabled: false
# aap_eda_overwrite: false
"""),
    "aap_ee.yml": ("AAP - set execution environment", "Red Hat Ansible Automation Platform", "", """\
## The execution environment, and which templates: run it with Check first - it lists every template it would
## change, from which EE to which; jobs that need another EE go in aap_ee_exclude
aap_ee_name: "All-in-one EE"                  # its name in AAP (Automation Execution > Infrastructure > Execution Environments)
aap_ee_project: "Site automation"             # your site-automation project's name in AAP
# aap_ee_exclude: [Network config backup, Network config load]   # e.g. Palo Alto jobs staying on the network EE
## A rebuild pushed with the next tag: the EE's new image - every template on it then runs it (no template need be picked)
# aap_ee_image: hub.example.mil/site-ee-all:3
"""),
    "act_fix_approved.yml": ("Apply approved ACT fix", "Machine", LINUX_CHECKS, ""),
    "act_old_copies.yml": ("ACT - find and replace old copies", "Machine", "", """\
## An act put on a host by hand (/usr/local/bin/act) runs instead of the jobs' ACT when a person types act. Run it as
## Check first: it says what it would do. Every job that can run ACT on a host does the same look (ACT on or off)
# site_act_old_bin: link                    # link (the old one kept in /opt/act/old) | delete (kept first) | report
# site_act_old_bins: [/usr/local/bin/act]   # where to look; a link into /opt/act is left alone
# site_act_install: false                   # true = also install missing /opt/act/act and link missing or dangling site_act_old_bins
# site_act_fix_user_model: false            # true = a user's saved genai.model set to the jobs' model (a backup beside it)
# report_email_to: [ops@yoursite.mil]
"""),
    "ad_health_report.yml": ("Active Directory health report", "Machine (Windows); SolarWinds (read-only) (optional: From SolarWinds); "
                             "Report database (optional: the replication trend, the SolarWinds snapshot)", "", ""),
    "ad_lockout.yml": ("Active Directory - account lockout", "Machine (Windows)", "", """\
## The survey asks for the account (ad_lockout_user, not required: empty = every account locked out now)
# ad_lockout_unlock: false                   # true = also unlock it (a survey question: Unlock it? no / yes)
# ad_lockout_exchange_servers: [EXCH*]       # your mail servers: a phone with the old password
"""),
    "cert_install_approved.yml": ("Certificate install - approved", "Machine, ServiceNow API (for the work notes)", "", ""),
    "cert_install_check.yml": ("Certificate install - check", "Machine, ServiceNow API", "", ""),
    "cert_restore.yml": ("Certificate restore", "Machine", "", """\
## Which backup - run it with Check (and a Limit) first: it lists them
# cert_restore_only: web01                  # the newest backup of each certificate whose name or subject matches
# cert_restore_backup: ''                   # or one backup, by its folder name
"""),
    "cert_report.yml": ("Certificate report", "Machine (Keystore password, SQL Server (certificate inventory): optional)", "check_certs", ""),
    "cert_renew_csr.yml": ("Certificate renewal - CSRs", "Machine, ServiceNow API (Keystore password: optional)", "check_certs", """\
servicenow_assignment_group: YOUR GROUP NAME   # who gets a ticket this job opens (a certificate with no ticket yet)
# cert_renew_servicenow: catalog                # set the PKI item and its answers in inventory
## Optional certificate catalog routing and PKI bulk ZIP (survey):
# cert_request_team: []                         # selected ServiceNow assignment groups
# cert_request_one_ritm: true                   # one RITM per selected team
# cert_request_task_wait: 120                   # seconds to wait for catalog tasks
# cert_request_assign_recheck: 10               # seconds before rechecking assignment groups
# cert_request_zip: false
# cert_request_csr_in_work_note: true
## Inventory settings: cert_request_teams and cert_request_team_hosts (docs/CERT_RENEWAL_CATALOG.md).
"""),
    "database_health.yml": ("Database health - MariaDB / MySQL", "Machine, MariaDB monitor (optional)", "check_mariadb", """\
## ACT (GenAI) looks at each host with findings (docs/ADDING_ACT.md)
# use_act: false
"""),
    "esxi_security.yml": ("ESXi - security settings", "VMware vCenter", "", ""),
    "esxi_network_check.yml": ("ESXi - network check", "VMware vCenter", "", """\
## The pings need Host > CIM > CIM interaction for the vCenter account (docs/VMWARE.md, "The ESXi network check")
# vm_hostnet_raw: true   # the first run, or a host that refuses a parameter: the first ping and the first failed one, whole
"""),
    "health_check.yml": ("Health check", "Machine (ACT model key with use_act; optional: Report database and SolarWinds (read-only) "
                         "for SolarWinds says, docs/SOLARWINDS_REPORTS.md)", LINUX_CHECKS, """\
## The checks to run: daily, weekly, all, or names, e.g. [disk, services]
# health_checks: [daily]
## ACT (GenAI) looks at each host with findings (docs/ADDING_ACT.md)
# use_act: false
"""),
    "horizon_api_test.yml": ("Horizon - API test", "Horizon API", "", """\
# horizon_test_user: jdoe                        # also find this user, as the user-help job does
"""),
    "horizon_capacity_report.yml": ("Horizon - capacity report", "Horizon API", "", ""),
    "horizon_desktops_check.yml": ("Horizon - desktops check", "Horizon API", "", """\
## In the broken desktops workflow (its first node): hand the list on and wait for the approval
# horizon_desktops_mode: approval
"""),
    "horizon_desktops_fix_approved.yml": ("Horizon - fix the approved desktops", "Horizon API", "", ""),
    "horizon_events_report.yml": ("Horizon - events report", "Horizon API", "", ""),
    "horizon_fslogix_report.yml": ("Horizon - FSLogix profiles report", "Windows file share", "", """\
## The folders that hold the users' FSLogix folders (VHDLocations), and SizeInMBs
# horizon_fslogix_shares: ['\\\\fileserver.example.mil\\profiles']
# horizon_fslogix_size_mb: 30000
"""),
    "horizon_health_report.yml": ("Horizon - health report", "Horizon API", "", ""),
    "horizon_host_maintenance_end.yml": ("Horizon - host maintenance end", "Horizon API", "", """\
## A survey: horizon_maint_host (text, required) - the ESXi host whose desktops leave maintenance mode
"""),
    "horizon_host_maintenance_plan.yml": ("Horizon - host maintenance plan", "Horizon API", "", """\
## Usually a survey on the host maintenance workflow: the ESXi host, the message
# horizon_maint_host: esx01.example.mil
"""),
    "horizon_host_maintenance_start.yml": ("Horizon - host maintenance start", "Horizon API", "", ""),
    "horizon_image_check.yml": ("Horizon - golden image check", "VMware vCenter, Machine (Windows)", "", """\
## The Limit: the golden VM as the Windows inventory names it. Its vCenter name, when it differs:
# horizon_image_vm: W11-Gold
"""),
    "horizon_image_push_approved.yml": ("Horizon - push the approved image", "Horizon API", "", ""),
    "horizon_image_push_plan.yml": ("Horizon - image push plan", "Horizon API", "", """\
## Usually a survey on the image push workflow: the pools, the golden image VM, its snapshot, the start
# horizon_push_pools: [POOL-NAME]
# horizon_push_base_vm: GOLDEN-IMAGE-VM
# horizon_push_snapshot: SNAPSHOT-NAME
"""),
    "horizon_internal_vms_report.yml": ("Horizon - internal VMs report", "VMware vCenter, Horizon API", "", ""),
    "horizon_logon_report.yml": ("Horizon - logon times report", "Horizon API", "", ""),
    "horizon_message_users.yml": ("Horizon - message users", "Horizon API", "", """\
## A survey: horizon_message (text, required), horizon_message_type, and who: horizon_message_pools or _users
"""),
    "horizon_session_cleanup.yml": ("Horizon - session cleanup", "Horizon API", "", ""),
    "horizon_sessions_report.yml": ("Horizon - sessions report", "Horizon API", "", """\
## The oldest Horizon Client to accept, per client type
# horizon_client_min_versions: {WINDOWS: '8.13', '*': '8.12'}
"""),
    "horizon_settings_report.yml": ("Horizon - settings report", "Horizon API", "", """\
## What the settings should be: {area.setting: value} - the first run without it lists every setting to copy from
# horizon_settings_baseline:
#   general.client_idle_session_timeout_policy: TIMEOUT_AFTER
#   connection_server.fips_mode_enabled: true
"""),
    "horizon_user_help.yml": ("Horizon - user help", "Horizon API", "", """\
## A survey: horizon_user (text, required) and horizon_user_action (look, logoff, disconnect, reset, restart, recover)
"""),
    "tenable_scan.yml": ("Tenable.sc - scan", "Tenable.sc API", "", """\
## The hosts: a group (or pattern) of this inventory - not the Limit. The policy and the repository: the first run
## (nothing set) lists what Tenable.sc offers; nothing is launched without both. Check launches nothing.
# tenable_scan_target: web_servers
# tenable_scan_policy: Basic Network Scan
# tenable_scan_repository: Main
"""),
    "auditd_tuning.yml": ("Linux - auditd tuning",
                          "Machine (with sudo)", "", """\
## The hosts: target (a group of this inventory) or the Limit - your container hosts
# target: container_hosts
## The workflow's first template ("Linux - auditd tuning - check") only: hand each host's changes to the approval and
## fail on purpose (NEEDS APPROVAL). Not on "Linux - auditd tuning".
# auditd_tuning_workflow: true
## By hand, without the workflow: the approved changes, each as the report's "Changes to approve" gives it, or its first
## word (backlog, queue, kernel, containers); "<host>: <line>" for one host. Run in Check first. Never a reboot.
# auditd_tuning_approved: [backlog, queue, kernel]
## ISSO approval needed first: also propose leaving the containers' storage out of the audit (05-containers.rules)
# auditd_container_exclude: true
# auditd_container_users: [svc_app]
"""),
    "fapolicyd.yml": ("fapolicyd",
                      "Machine (with sudo); ACT model key with fapolicyd_act", "", """\
## The hosts: target (a group of this inventory) or the Limit
# target: app_servers
## Blocks since (ausearch -ts): recent (10 minutes), today, yesterday, this-week, boot (the workflow's check: yesterday)
# fapolicyd_since: today
## Workflow 36's first template ("fapolicyd - check") only: hand each host's changes to the approval and fail on
## purpose (NEEDS APPROVAL). Not on "fapolicyd - approved".
# fapolicyd_workflow: true
## ACT explains what fapolicyd blocked, in the report (the "ACT model key" credential on the template)
# fapolicyd_act: true
## By hand, without the workflow: the approved changes, each exactly as the report's "Changes to approve" gives it -
## after your security approval. Run in Check first. Empty (the default): read only.
# fapolicyd_approved:
#   - "trust file access: /etc/fapolicyd/trust.d/app root:root 0600 -> root:fapolicyd 0644"
#   - "enable fapolicyd at boot (it is disabled)"
#   - "permissive: 0 -> 1"
#   - "restart fapolicyd (it is inactive)"
#   - "trust file: /opt/app/tool size 51320 sha256 6f0c...e1"
#   - "trust update: /opt/vendor/agent size 90112 sha256 1d4e...07"
#   - "reload trust database (fapolicyd-cli --update)"
#   - "reinstall package: coreutils-8.32-35.el9.x86_64 (/usr/bin/ls does not match it)"
#   - "remove rule: 99-local.rules: allow perm=any all : dir=/usr/lib/"
#   - "permissive: 1 -> 0"
"""),
    "fapolicyd_denials.yml": ("fapolicyd denials", "Machine, ACT model key (Teams webhook: optional)", "", """\
## The hosts: target (a group of this inventory) or the Limit
# target: app_servers
## Denials since (ausearch -ts): recent (10 minutes), today, yesterday, this-week, boot
# fapolicyd_since: today
## ACT statuses that fail the host, after the report ([] = never)
# fapolicyd_fail_on: [error]
"""),
    "log_analysis.yml": ("Log analysis", "Machine (Machine (Windows) for Windows hosts), ACT model key (not with log_analysis_act: false)", "", """\
## The hosts: target (a group of this inventory) or the Limit. A survey: log_analysis_question, log_analysis_since / log_analysis_until
# target: web
# log_analysis_profiles: [nginx, sssd]          # vcsa, mid_server, iis, sql_server, nginx, httpd, mariadb, podman, sssd, idm, auditd, aap
"""),
    "net_perf_report.yml": ("Network performance report", "Machine", "", """\
## The targets every host of the job measures (ping; with a port, a timed TCP connect too); more per group or host
## in net_perf_targets_extra
net_perf_targets: [{name: Gateway, host: GATEWAY-ADDRESS}, {name: DC01, host: DC-NAME, port: 389}]
## The OCSP responders, asked from every host (with cert and issuer: a real OCSP request)
# net_perf_ocsp: [{name: OCSP, url: "http://OCSP-SERVER", cert: files/ocsp/test-user.pem, issuer: files/ocsp/issuing-ca.pem}]
"""),
    "incident_aar.yml": ("Outage AAR - Word document", "none (ACT model key for the ACT options)", "", """\
## What to write comes from the template's survey: run "AAP - incident document surveys" once (docs/INCIDENT_DOCS.md).
## The logo, banner and instructions are usually in all.yml (report_logo_file, incident_docs_banner, incident_aar_instructions).
"""),
    "incident_sop.yml": ("SOP - Word document", "none (ACT model key for the ACT options)", "", """\
## What to write comes from the template's survey: run "AAP - incident document surveys" once (docs/INCIDENT_DOCS.md).
"""),
    "incident_docs_survey.yml": ("AAP - incident document surveys", "Red Hat Ansible Automation Platform", "", """\
## Run it with Check first: it then only reads, and lists the questions it would add to the two templates
# incident_docs_survey_project: "Site automation"   # only the templates of your project (its name in AAP)
"""),
    "disk_report.yml": ("Linux - disk space report", "Machine", "check_disk", """\
## Read-only; the job stays green. Its limits are disk_report_warn_pct / disk_report_crit_pct (85, 90; in the
## check_disk part below), not check_disk_warn_pct / check_disk_crit_pct (the health check's)
"""),
    "linux_before_after.yml": ("Linux - before and after", "Machine (with sudo)", "", """\
## Run with before_after_step: before before a change, then before_after_step: after afterwards (Limit picks the hosts).
## Snapshots stay on each server in /var/lib/site-automation/before-after/ (root only). Differences do not fail the job.
"""),
    "linux_idm_join.yml": ("Linux - join IdM", "Machine, IdM inventory, ACT model key (with use_act), Red Hat Ansible Automation Platform (with idm_join_sync_inventory)", "", ""),
    "linux_pcp_enable.yml": ("Linux - PCP enable", "Machine", "", ""),
    "podman_inventory.yml": ("Podman - container inventory", "Machine, Report database", "", """\
## Set the Limit to the Linux container hosts. Each run stores a Podman inventory snapshot in the report database.
"""),
    "podman_container_action.yml": ("Podman - container action", "Machine", "", """\
## The survey selects one inventory host, owner, container and action. Check mode previews the action.
"""),
    "linux_sw_inventory.yml": ("Linux - software inventory",
                               "Machine (optional: Windows file share)", "", """\
## Read-only on the hosts; run it nightly (02:00) with a Limit. Exports: shield text files per host, CSV and JSON
## (sw_inventory_outputs); a share with sw_inventory_share and the Windows file share credential (docs/LINUX_SW_INVENTORY.md)
"""),
    "ontap_health_report.yml": ("NetApp ONTAP health report", "NetApp ONTAP", "", ""),
    "ontap_hardware_report.yml": ("NetApp ONTAP hardware inventory", "NetApp ONTAP", "", ""),
    "ontap_capacity_trends.yml": ("NetApp ONTAP - capacity trends",
                                  "NetApp ONTAP, Red Hat Ansible Automation Platform (optional: Report database)", "", """\
## Run it every day on a schedule: each run adds one point, a trend needs 3 (docs/NETAPP.md, "Capacity trends")
"""),
    "solarwinds_node_manage.yml": ("SolarWinds - unmanage / re-manage hosts",
        "SolarWinds (manage nodes) (VMware vCenter with sw_node_cluster)", "", """\
## Pick nodes from the survey list (refreshed by SolarWinds - refresh node pick list) or fill in hosts/cluster and the reason.
## Check always previews the action.
# sw_node_hosts: [esx01.example.mil]
# sw_node_cluster: cluster1
# sw_node_reason: Planned maintenance
"""),
    "solarwinds_pick_refresh.yml": ("SolarWinds - refresh node pick list",
        "SolarWinds (read-only), Red Hat Ansible Automation Platform", "", """\
## Run on a schedule (e.g. every 30 minutes) to refresh sw_node_picked on SolarWinds - unmanage / re-manage hosts.
## Keeps the existing survey list if SolarWinds cannot be read or returns no matching nodes.
# sw_pick_where_names: ["*app*", "*sw*"]
# sw_pick_max: 1000
"""),
    "vmware_host_maintenance.yml": ("VMware - host maintenance mode",
        "VMware vCenter", "", """\
## Fill in hosts or a cluster and the reason in the survey. Check always previews the action.
# vmware_host_maint_hosts: [esx01.example.mil]
# vmware_host_maint_cluster: cluster1
# vmware_host_maint_reason: Planned maintenance
"""),
    "ontap_snapshot_delete.yml": ("NetApp - delete snapshots", "NetApp ONTAP (write)", "", ""),
    "ontap_snapshot_estimate.yml": ("NetApp - snapshot reclaim estimate", "NetApp ONTAP (read)", "", ""),
    "ontap_volume_expand.yml": ("NetApp - expand a volume",
                                "NetApp ONTAP (a role that may modify volumes and LUNs) (optional: VMware vCenter, ServiceNow API)", "", """\
## One volume per run, picked from the survey's list ("NetApp - refresh volume list" writes it); no approval
## Check = the plan only. The VMware vCenter credential lets it rescan the hosts and expand the datastore (else: steps by hand)
## ontap_expand_incident: create needs the ServiceNow API credential and ontap_expand_incident_group
"""),
    "ontap_volume_list.yml": ("NetApp - refresh volume list",
                              "NetApp ONTAP, Red Hat Ansible Automation Platform (optional: VMware vCenter, for the datastore names; "
                              "Report database, for the portal's NetApp page)", "", """\
## Run it on a schedule (e.g. every 30 minutes); it writes the Volume list of ontap_expand_templates' survey
"""),
    "ucs_inventory_report.yml": ("Cisco UCS inventory", "Cisco UCS Manager", "", """\
## Each domain's UCS Manager address (the fabric interconnects' cluster address); put it in all.yml if you like
ucs_domains: [ucs01.yoursite.mil]
# ucs_validate_certs: false                    # UCS Manager's own self-signed certificate (or ucs_ca_path: its CA file)
"""),
    "solarwinds_snapshot.yml": ("SolarWinds - snapshot", "SolarWinds (read-only), Report database", "", """\
## Schedule it every 10 minutes, Concurrent jobs off (docs/REPORT_DATABASE.md, "The SolarWinds snapshot")
## SolarWinds' address, when the credential has none
# solarwinds_url: orion.yoursite.mil
## A node custom property that names a person: never kept
# solarwinds_snapshot_skip_properties: [Contact]
"""),
    "patch_hosts.yml": ("Patch hosts", "Machine (VMware vCenter with patch_snapshot; SolarWinds (manage nodes) optional)", "", """\
## Batches: how many hosts at a time (here or in a survey - in all.yml it does nothing); 1 = one by one
# patch_serial: 10
## A VMware snapshot "patching" of each VM right before it is patched (attach a VMware vCenter credential too)
# patch_snapshot: true
## The report (1.74.0): who gets it - the website too with report_web_dest in all.yml
# report_email_to: [patching-team@yoursite.mil]
## A host that fails or is lost is listed and the others go on (false = the rollout stops there)
# patch_continue_on_failure: true
## The job fails at its end when a host could not be patched (false = green; the report still lists them)
# patch_fail_on_could_not: true
## Patch by hand (1.74.1, in all.yml): never patched or rebooted by this job, only checked and listed in the report
# patch_by_hand_hosts: [db01, "app0?.example.mil"]
# patch_by_hand_groups: [oracle_db]
## Never a reboot (in all.yml): false = no reboot, whatever automatic_restarts or the survey say
# patch_reboot_allowed: false
"""),
    "poam_status.yml": ("POA&M status", "STIG Manager API (optional)", "", ""),
    "report_web_copy.yml": ("Report website - copy", "Machine (Windows), Red Hat Ansible Automation Platform", "", """\
## Schedule it (every 15 minutes); run it with Check first: it lists what it would copy. report_web_copy: true,
## report_web_host, report_web_dest and report_web_url belong in all.yml - the report jobs read them too
# report_web_copy_jobs: [907, 908]               # these AAP jobs' pages again (job IDs), whatever was copied before
"""),
    "stigman_health.yml": ("STIG Manager - health", "Machine, STIG Manager API, MariaDB monitor (for the database container)", "", """\
## The address people use and the nodes (or the inventory groups stigman and stigman_db); put them in all.yml
stigman_health_api: https://stigman.yoursite.mil/api
# stigman_health_nodes: [{name: stig01, url: "https://stig01.yoursite.mil/api"}, {name: stig02, url: "https://stig02.yoursite.mil/api"}]
"""),
    "stigman_availability.yml": ("STIG Manager - availability", "Red Hat Ansible Automation Platform (optional); STIG Manager API (only for Keycloak's address)", "", """\
## Every 5 to 15 minutes (Concurrent jobs off); quiet when up, red when down. stigman_health_api and the nodes as for
## STIG Manager - health (all.yml)
# availability_report_on: [critical, warning]    # also email when slow, flaky or one node is down (default: only when down)
"""),
    "service_fix_approved.yml": ("Service watch - apply approved fix", "Machine", "", ""),
    "service_watch.yml": ("Service watch - check", "Machine (ACT model key: optional)", "", ""),
    "servicenow_catalog_test.yml": ("ServiceNow - catalog test", "ServiceNow API", "", """\
cert_renew_catalog_item: YOUR PKI ITEM           # its name exactly as the catalog shows it, or its sys_id
# servicenow_catalog_test_order: false           # true = also order it once, with a test CSR (the PKI gets a request)
"""),
    "servicenow_health.yml": ("ServiceNow health", "ServiceNow API (Machine (Windows) for the MID Server hosts; Machine and "
                              "MariaDB monitor for a self-hosted instance's nodes and database host)", "", """\
## The MID Server hosts: a group servicenow_mid_hosts in the Windows inventory this template runs with
# servicenow_mid_expected: [MID01, MID02]          # these must be in the instance's MID Server list
## A self-hosted instance: the groups servicenow_nodes and servicenow_db_hosts in the Linux inventory. AAP gives a template
## one inventory and one Machine credential: two templates - this one with the Windows inventory and mids, a second
## ("ServiceNow health - nodes") with the Linux inventory, its Machine credential, MariaDB monitor and nodes
# servicenow_health_part: mids                     # all (default: both, one inventory with both), mids, nodes
"""),
    "servicenow_availability.yml": ("ServiceNow - availability", "ServiceNow API, Red Hat Ansible Automation Platform (optional)", "", """\
## Every 5 to 15 minutes (Concurrent jobs off); quiet when up, red when down. With the AAP credential the report also
## gives the availability over a day, a week and a month (from this template's own runs)
# availability_report_on: [critical, warning]    # also email when slow or flaky (default: only when down)
"""),
    "servicenow_demand_publish.yml": ("ServiceNow - demand publish", "ServiceNow API (writer), Report database", "", """\
## The portal supplies demands_publish_id through the optional text survey. Do not schedule.
"""),
    "servicenow_demand_sync.yml": ("ServiceNow - demand sync", "ServiceNow API, Report database", "", """\
## Every 15 minutes (Concurrent jobs off). Strictly read-only GET on ServiceNow dmn_demand for demands tracked in
## /portal/demands (plus optional import from assignment groups or a pasted ServiceNow encoded query).
# servicenow_demand_sync_interval_minutes: 15
# servicenow_demand_sync_batch_size: 50
# demands_text_per_run: 50                       # cache attachment text even with reviews off
# demands_act_review: false                       # draft reviews after sync
# demands_act_per_run: 5
## Optional import (both empty = refresh only demands the portal already knows):
# demands_sn_import_groups: []                     # assignment group names or 32-hex sys_ids
# demands_sn_import_query: ""                      # encoded query pasted from a ServiceNow dmn_demand list filter
# demands_sn_import_states: []                     # optional state filter (empty = any state)
# demands_sn_import_max: 500                       # max rows paged per run
"""),
    "servicenow_war.yml": ("ServiceNow - weekly activity report", "ServiceNow API (ACT model key: optional)", "", """\
## The assignment group(s), exactly as ServiceNow names them; the week: the last 7 days (a Friday run), or last-week (a Monday run)
servicenow_war_groups: [YOUR GROUP NAME]
# servicenow_war_period: last-week            # days (the last servicenow_war_days), last-week, this-week, dates (servicenow_war_since/_until)
# servicenow_war_act: true                    # ACT writes the narrative (an ACT model key credential on the template)
"""),
    "servicenow_insights.yml": ("ServiceNow - ticket insights", "ServiceNow API (ACT model key: for the runs that ask ACT; Report database: for the trends)", "", """\
## The window: the last N months up to now (or servicenow_insights_days); every group, a page per team
servicenow_insights_months: 6
# servicenow_insights_groups: [YOUR GROUP NAME]  # empty = every group (the whole site)
# report_email_to: [YOUR LEADS]                  # optional: the page on the report website is the report
## SLA targets in hours by priority (the defaults shown; better in all.yml) - set both tables, the setting is replaced whole
# servicenow_insights_sla_targets:
#   incident: {"1": 8, "2": 16, "3": 144, "4": 240, "5": 480}
#   sc_req_item: {"1": 48, "2": 144, "3": 240, "4": 480, "5": 960}
"""),
    "servicenow_test_ticket.yml": ("ServiceNow - test ticket", "ServiceNow API", "", """\
servicenow_assignment_group: YOUR GROUP NAME   # exactly as in ServiceNow
# servicenow_test_resolve: false               # leave the test ticket open to look at
"""),
    "servicenow_tickets.yml": ("ServiceNow tickets", "ServiceNow API", "", """\
servicenow_assignment_group: YOUR GROUP NAME   # exactly as in ServiceNow
"""),
    "servicenow_clone_setup_access.yml": ("ServiceNow clone - set up access",
                                          "Machine, ServiceNow clone PROD database, ServiceNow clone DEV database (ServiceNow clone PROD DB admin, ServiceNow clone DEV DB admin: optional when an admin runs with unix_socket root or admin option files)",
                                          "servicenow_clone", """\
## Run once / repair by an ADMIN (Check first): proves PROD != DEV, creates/updates least-privilege svc_aap MariaDB accounts, reports mysql.global_priv socket-auth accounts (root/mysql), writes /etc/snclone/svc_aap.cnf (dir 0700, file 0600, owner mysql) inside each container, and copies optional root-owned DEV snclone_property_script_source (O_NOFOLLOW) to /root/.snclone/sys_prop_script.sh (0700 root) + sha256.
## Does NOT touch Linux users, SSH keys, or /etc/sudoers.d/svc_aap (follow docs/SERVICENOW_CLONE_ACCESS.md).
# snclone_service_user: "svc_aap"                # MariaDB service account name
# snclone_db_client_host: "localhost"            # 'localhost' for container-exec Unix socket
"""),
    "servicenow_clone_check_access.yml": ("ServiceNow clone - check access",
                                          "Machine",
                                          "servicenow_clone", """\
## Read-only: first node of "ServiceNow - clone PROD to DEV" and runnable standalone.
## Checks SSH, sudo -n -l, podman inspect, in-container client option file (SELECT 1), SHOW GRANTS, MariaDB 10.6.x, dump client and host backup dir.
# snclone_check_sudo: true                       # parse sudo -n -l for allowed podman/systemctl and refused commands
"""),
    "servicenow_clone_preflight.yml": ("ServiceNow clone - 01 preflight",
                                       "Machine",
                                       "servicenow_clone", """\
## Normally launched via workflow "ServiceNow - clone PROD to DEV" (all snclone_* settings live in group_vars/all.yml).
# snclone_run_id: ""                             # empty = generate Berlin-time run ID; set to reuse/inspect a run
"""),
    "servicenow_clone_prod_dump.yml": ("ServiceNow clone - 02 PROD dump",
                                       "Machine",
                                       "servicenow_clone", """\
## Requires preflight marker in <snclone_backup_host_dir>/<snclone_run_id>/.
# snclone_run_id: ""                             # handed on by preflight, or entered in survey to resume
"""),
    "servicenow_clone_snapshot_dev.yml": ("ServiceNow clone - snapshot DEV",
                                          "Machine, VMware vCenter",
                                          "servicenow_clone", """\
## The workflow runs it twice (pre: after 02 PROD dump; post: after 08 restore PROD): a disk-only snapshot of snclone_dev_vm_name.
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
# snclone_snapshot_kind: pre                     # pre or post (the workflow node sets it)
"""),
    "servicenow_clone_stop_dev.yml": ("ServiceNow clone - 04 stop DEV", "Machine, Red Hat Ansible Automation Platform", "servicenow_clone", """\
## Stops snclone_dev_app_units on snclone_dev_app_hosts and verifies inactive before DEV export (workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_dev_export.yml": ("ServiceNow clone - 05 DEV export",
                                        "Machine",
                                        "servicenow_clone", """\
## Write-once per run: exports all 39 DEV keep-tables with COUNT(*) + sys_id SHA-256 and runs admin-installed DEV /root/.snclone/sys_prop_script.sh safely (stdin closed).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_drop_create.yml": ("ServiceNow clone - 07 drop and create DEV",
                                         "Machine, Red Hat Ansible Automation Platform",
                                         "servicenow_clone", """\
## Destructive stage (workflow-approved only, after "drop DEV database" approval): drops and recreates DEV with saved charset/collation.
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_restore_prod.yml": ("ServiceNow clone - 08 restore PROD",
                                          "Machine, Red Hat Ansible Automation Platform",
                                          "servicenow_clone", """\
## Streams verified PROD dump directly from host path into recreated DEV database and verifies base table count and row data (workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_reimport_dev.yml": ("ServiceNow clone - 10 reimport DEV tables",
                                          "Machine, Red Hat Ansible Automation Platform",
                                          "servicenow_clone", """\
## Re-imports all DEV keep-tables fail-fast from host paths and verifies COUNT(*) and sys_id SHA-256 match stage 05 (workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_apply_props.yml": ("ServiceNow clone - 11 apply property updates",
                                         "Machine, Red Hat Ansible Automation Platform",
                                         "servicenow_clone", """\
## Applies strict validated property UPDATE statements (no backslashes) fail-fast (no values logged; removes SQL file after apply; workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_resets.yml": ("ServiceNow clone - 12 runtime resets and mail off",
                                    "Machine, Red Hat Ansible Automation Platform",
                                    "servicenow_clone", """\
## Truncates exact 3 runtime tables (=0, refuses keep-table overlap) and disables DEV email properties (=false; workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_sso.yml": ("ServiceNow clone - 13 SSO redirect",
                                 "Machine, Red Hat Ansible Automation Platform",
                                 "servicenow_clone", """\
## Sets glide.authenticate.sso.redirect.idp to the saved active DEV IdP sys_id (never picks first active row; workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_saml.yml": ("ServiceNow clone - 14 SAML URLs",
                                  "Machine, Red Hat Ansible Automation Platform",
                                  "servicenow_clone", """\
## Updates saml2_update1_properties issuer/service_url/audience on PROD-domain rows to DEV URLs (workflow-approved only).
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "servicenow_clone_start_dev.yml": ("ServiceNow clone - 15 start DEV and verify",
                                       "Machine, Red Hat Ansible Automation Platform",
                                       "servicenow_clone", """\
## After "start DEV" approval: starts DEV units, verifies active, checks mail off, SSO redirect, counts and reports.
# snclone_run_id: ""                             # handed on by workflow, or entered in survey to resume
"""),
    "mail_relay_approved.yml": ("Mail relay - apply the approved whitelist change", "Machine", "", ""),
    "mail_relay_format.yml": ("Mail relay - format the whitelist", "Machine and VMware vCenter (read-only), both", "", """\
mail_relay_group: mail                   # your mail relay group
## launch it as Check first: the report shows each relay's new list and the names found
"""),
    "mail_relay_unused.yml": ("Mail relay - unused addresses plan", "Machine", "", """\
mail_relay_group: mail                   # your mail relay group
## step 1 of the workflow "Mail relay - remove unused addresses" (then Approval, then the apply template);
## report_email_to on the workflow. Six months by default: mail_relay_unused_days
"""),
    "mail_relay_plan.yml": ("Mail relay - whitelist plan", "Machine", "", """\
## Usually set on the two workflows, not here: Variables of "Mail relay - add an IP" = mail_relay_action: add,
## of "Mail relay - remove an IP" = mail_relay_action: remove; a survey on each: mail_relay_ip (textarea, required:
## one address, a subnet or several separated by commas), mail_relay_comment (add only: text, required, 3-200
## characters); report_email_to for both emails; mail_relay_group: your relay group (on both workflows)
# mail_relay_action: add
# mail_relay_ip: 198.51.100.3, 203.0.113.0/28
# mail_relay_comment: "Payroll app (svc-payroll)"
"""),
    "net_cert_report.yml": ("Network device certificate report", "none - no login to the devices "
                            "(SQL Server (certificate inventory): optional)", "", ""),
    "net_cert_renew.yml": ("Network device certificate renewal", "ServiceNow API (Machine for the Cisco devices, network_cli: only with "
                           "net_cert_cisco_csr)", "", """\
servicenow_assignment_group: YOUR GROUP NAME   # who gets the incidents (exactly as in ServiceNow)
"""),
    "net_config_backup.yml": ("Network config backup", "Machine for the Cisco devices (network_cli), Palo Alto PAN-OS API, "
                              "Network config git repository (ServiceNow API: only with net_config_tickets)", "", """\
net_config_git_repo: ssh://git@GIT-SERVER/netops/configs.git   # your PRIVATE, internal repository (or net_config_store: share)
"""),
    "net_config_load.yml": ("Network config load", "Machine for the Cisco devices (network_cli), Palo Alto PAN-OS API, ServiceNow API "
                            "(Network config git repository: for a restore from git)", "", """\
net_config_git_repo: ssh://git@GIT-SERVER/netops/configs.git   # the backups' repository (for a restore)
## net_config_change (the change request, in Implement): a survey question, or the launch's extra variables
"""),
    "stig_drift_report.yml": ("STIG drift report", "Machine, STIG Manager API; Windows file share with check_stig_evaluate_answers", "check_stig", """\
## STIG Manager's API (empty: each scan is compared only with the host's last one). The login: the "STIG
## Manager API" credential - your autostig client, or another with stig-manager:collection:read
check_stig_stigman_api: https://STIGMAN-SERVER/api
## Each host's collection: set it per group or host in your inventory (empty: every collection the client reads)
# check_stig_stigman_collection: RHEL Servers
## Evaluate-STIG's answer files on a Windows share, copied to each host for the run (the "Windows file share"
## credential; docs/STIG_DRIFT.md, "Answer files from a Windows share") - usually in all.yml
# check_stig_evaluate_answers: '\\\\fileserver.yourdomain.mil\\stig\\AnswerFiles'
"""),
    "evaluate_stig_update.yml": ("Evaluate-STIG - update", "Machine (with sudo)", "", """\
## The new Evaluate-STIG zip: in YOUR repository (listed in .site-local), playbooks/files/evaluate-stig/ - the newest
## version there is taken. The folder on the hosts is check_stig_evaluate (all.yml, as for the STIG jobs).
## Run it with Check first: it lists each host's version and what it would do.
# target: rhel_servers
# evaluate_stig_update_zip: files/evaluate-stig
# evaluate_stig_update_keep: [AnswerFiles]          # your own answer files in Evaluate-STIG's folder, carried over
"""),
    "stig_answer_keys.yml": ("STIG - answer file generator", "Machine, STIG Manager API, ACT model key (with answer_keys_act)", "check_stig", """\
## 1.75.0 / 1.76.0: the Evaluate-STIG answer keys, ready to copy into YOUR answer file - nothing is written anywhere.
## The Linux hosts with Evaluate-STIG (pwsh) and, 1.105.0, Windows Server 2019, 2022 and 2025 hosts over WinRM: target - a group, many hosts (at most answer_keys_max_hosts) - or the Limit;
## one block per rule per STIG (RHEL 8, 9, 10). Prompt on launch (or a survey) for these:
target: rhel_servers
## The rules: a list (RHEL 8, 9 and 10 ids mixed: each host takes those of its STIG) - or an empty list []: the rules
## STIG Manager has Not Reviewed for each host (answer_keys_pick not_reviewed - the default; open or both too),
## answer_keys_cat, at most answer_keys_max_rules per STIG
answer_keys_rules: [V-257777, V-257928]
# answer_keys_pick: both
# answer_keys_cat: [1, 2]
## The site's own values some rules need (docs/STIG_ANSWER_KEYS.md, "Site values"); a survey may give them as text
# answer_keys_values:
#   min_release: '9.4'
#   world_writable_owners: [root, sys, bin, appuser]
## The scanner's settings, as the STIG drift report (check_stig_evaluate ...); STIG Manager read with GET only
check_stig_evaluate: /opt/Evaluate-STIG
check_stig_stigman_api: https://STIGMAN-SERVER/api
## No ACT drafts (a rule no fixed pattern fits is then written by hand)
# answer_keys_act: false
## 1.77.0, the cross-check: Evaluate-STIG, STIG Manager, the code and ACT side by side for each block (ACT gets
## DISA's check text and the host's read-only evidence, never the code); at most this many ACT calls a run
# answer_keys_cross_check: false
# answer_keys_cross_check_act_max: 50
"""),
    "stig_answer_keys_try.yml": ("STIG answer keys - try my answer file", "Machine, Windows file share (when the answer files are on a share)", "check_stig", """\
## 1.77.0: what YOUR answer files do on test hosts - Evaluate-STIG twice for the rules you pick (without them, then with
## them); nothing is written anywhere, the hosts keep nothing. Test hosts: target and the Limit. Prompt on launch for these:
target: rhel81.example.mil,rhel82.example.mil
answer_keys_rules: [V-230221, V-230318]
## Your answer files and Evaluate-STIG, as the STIG drift report reads them (docs/STIG_DRIFT.md)
check_stig_evaluate: /opt/Evaluate-STIG
check_stig_evaluate_answers: '\\\\fileserver.yourdomain.mil\\stig\\AnswerFiles'
## Your AnswerKey (only this pair of check_stig_evaluate_args is used here)
# check_stig_evaluate_args: [--AnswerKey, SITEA]
## At most this many test hosts in one run
# answer_keys_try_hosts: 10
"""),
    "stig_recheck.yml": ("STIG recheck", "Machine, STIG Manager API; Windows file share with check_stig_evaluate_answers", "check_stig", """\
## What to check again is read from STIG Manager (the same settings and "STIG Manager API" credential as the STIG
## drift report); the scanner too (check_stig_scanner, check_stig_evaluate ...)
check_stig_stigman_api: https://STIGMAN-SERVER/api
## Each host's collection: set it per group or host in your inventory (empty: every collection the client reads)
# check_stig_stigman_collection: RHEL Servers
## Only what STIG Manager has Open (default: Open and Not Reviewed)
# check_stig_recheck: [open]
## Until Evaluate-STIG has STIG Manager's STIG revision: write the earlier revision's Not a Finding / Not Applicable
## where the old scan agrees (held back otherwise; each review's comment says it was carried forward)
# check_stig_recheck_carry_forward: true
## Workflow 37's check ("STIG recheck - check") only: what to write to STIG Manager in the report, handed to the
## approval and "STIG Manager - update", the job fails on purpose (NEEDS APPROVAL). This job itself never writes.
# check_stig_update_workflow: true
## With it: a host with no asset in STIG Manager gets one in check_stig_stigman_collection, once approved (the
## update's client needs the Manage grant there)
# check_stig_update_create_assets: true
## 1.83.0, "STIG - drift scan and upload" (its check template sets these): a host with no asset scanned in full and
## planned by the checklist import's planner - its collection, else the first of check_stig_stigman_collection_routes
## that fits (usually in all.yml)
# check_stig_update_new_by_import: true
# check_stig_stigman_collection_routes: [{match: "*APP*", collection: "<your collection>"}, {os: rhel, collection: "<your collection>"}]
"""),
    "stig_full_scan.yml": ("STIG - full scan - Linux check", "Machine, STIG Manager API; Windows file share with check_stig_evaluate_answers", "check_stig", """\
## 1.83.0, "STIG - full scan and upload": every rule of each Linux host scanned (Evaluate-STIG) and planned as a review;
## STIG Manager - update writes it after the approval. STIG Manager's address and the scanner: as for the STIG drift
## report (usually in all.yml)
check_stig_stigman_api: https://STIGMAN-SERVER/api
## On the workflow's check template (it sets it): the plan handed on, the job fails on purpose (NEEDS APPROVAL)
# check_stig_update_workflow: true
## Where a new asset goes: a host's own collection (per group or host), else the first route that fits (all.yml)
# check_stig_stigman_collection: RHEL Servers
# check_stig_stigman_collection_routes: [{match: "*APP*", collection: "<your collection>"}, {os: rhel, collection: "<your collection>"}]
"""),
    "win_stig_full_scan.yml": ("STIG - full scan - Windows check", "Machine (Windows), STIG Manager API", "win_check_stig", """\
## 1.83.0, "STIG - full scan and upload", beside the Linux check: every rule of every STIG Evaluate-STIG finds on each
## Windows server, planned as a review, handed on as stigman_update_plan_windows (its own gate, the same approval).
## STIG Manager's address: as for the drift reports (usually in all.yml)
check_stig_stigman_api: https://STIGMAN-SERVER/api
## On the workflow's check template (it sets these): the plan handed on, NEEDS APPROVAL
# check_stig_update_workflow: true
# check_stig_update_plan_var: stigman_update_plan_windows
## Evaluate-STIG on the servers, as for the Windows STIG drift report (empty = newest version found;
## win_check_stig_evaluate_fix_acl: true locks down only the chosen Evaluate-STIG folder before running as SYSTEM)
# win_check_stig_evaluate: 'C:\\Evaluate-STIG'
# win_check_stig_evaluate_fix_acl: true
## Where a new asset goes: a server's own collection (per group or host), else the first route that fits (all.yml)
# check_stig_stigman_collection_routes: [{os: windows, collection: "<your collection>"}]
"""),
    "stigman_ckl_import.yml": ("STIG Manager - import checklists", "STIG Manager API (read-only is enough; with stigman_ckl_import_auto the client that writes), Windows file share", "stigman_ckl_import", """\
## Workflow 40's check: the checklists (CKL, CKLB) on your share matched to STIG Manager - the reviews to write and the new
## assets, handed to the approval; playbooks/stigman_update.yml writes them after it. STIG Manager's address:
## check_stig_stigman_api, as for the reports (usually in all.yml)
# check_stig_stigman_api: https://STIGMAN-SERVER/api
## On workflow 40's check template only (a copy of this one): hand the plan on, NEEDS APPROVAL
# stigman_ckl_import_workflow: true
stigman_ckl_import_src: '\\\\fileserver.yourdomain.mil\\stig\\ckl'
stigman_ckl_import_collection: VMware
## As STIG Manager Watcher (0.76.0), on a schedule: a host's asset looked for in these collections too (written to each
## that has the STIG; the collection above is then the staging one, for hosts found nowhere), the reviews of assets that
## are there written at once (all: new assets too - the credential is then the client that writes), and the files done
## with moved to imported/<date>/ (the share's account needs Modify)
# stigman_ckl_import_collections: ['*']
# stigman_ckl_import_auto: existing
# stigman_ckl_import_move: true
## The STIG compliance scorecard (1.58.0). Make it a survey question on the template (and on workflow 40) - Multiple
## Choice: import / import and scorecard / scorecard - or set it here. scorecard = the scorecard alone: no folder read,
## nothing written. For last week's numbers attach a "Red Hat Ansible Automation Platform" credential
# stigman_ckl_import_mode: import and scorecard
## Only these collections on it (default: every collection the client reads)
# stigman_scorecard_collections: ['SITEA - RHEL 9', 'SITEA - Windows Server 2022']
"""),
    "stigman_update.yml": ("STIG Manager - update", "STIG Manager API (the client that may write reviews)", "", """\
## Workflow 37's (and 40's) step after the approval: it writes the reviews the STIG recheck's (or the checklist import's) check listed (stigman_update_plan,
## handed on by the workflow) - and the new assets it listed (check_stig_update_create_assets, the import: the Manage grant) - and nothing else. STIG Manager's address: check_stig_stigman_api, as for the reports
## (usually in all.yml)
# check_stig_stigman_api: https://STIGMAN-SERVER/api
"""),
    "triage_windows_target.yml": ("Triage - Windows target check", "none", "", """\
## Workflow 44 supplies target and finding_id. Use the Windows inventory without a Limit prompt.
# target: ""                       # set by workflow 44: the finding's inventory host
# finding_id: ""                   # set by workflow 44: eventlog:... selects the Windows branch
"""),
    "workflow_end.yml": ("Workflow end - nothing to approve", "none", "", """\
## Supplied by the mail relay plan job. Leave it unset on the template.
# mail_relay_outcome: ""
"""),
    "workflow_gate.yml": ("Workflow gate - has a plan", "none", "", """\
## The step between a check and its approval (1.67.0): it goes on only when the check handed on a plan. Give each
## workflow's gate step its own Variables line (the check's artifact) - docs/WORKFLOWS_AND_SCHEDULES.md, "The gate"
# workflow_gate_var: stigman_update_plan
"""),
    "stigman_deploy.yml": ("STIG Manager - deploy", "Machine, STIG Manager database, TLS certificate", "", ""),
    "vmware_ask_deploy.yml": ("VMware ask - deploy", "Machine, VMware vCenter, ACT model key", "", """\
## The podman network of STIG Manager's nginx container (docs/VMWARE_ASK.md, step 1: sudo podman ps): the page joins
## it and sits behind that nginx at /ask/ - its mTLS (the card) says who asks; the job never changes STIG Manager
vmware_ask_network: stigman
## The site's execution environment image (Python, ansible-core and pyVmomi are in it), from your automation hub
vmware_ask_image: aap.example.mil/site-ee-all:1
## The page's address, as people open it
vmware_ask_public_url: https://stigman.example.mil/ask/
"""),
    "site_portal_sources.yml": ("Site portal - sources", "Red Hat Ansible Automation Platform", "", ""),
    "site_portal_source_login.yml": ("Site portal - source login", "Machine", "", ""),
    "site_portal_refresh_ldap.yml": ("Site portal - refresh LDAP login", "Machine, LDAP Bind Account", "", ""),
    "site_portal_refresh_act_key.yml": ("Site portal - refresh ACT key", "Machine, ACT model key", "", ""),
    "site_portal_deploy.yml": ("Site portal - deploy", "Machine, Red Hat Ansible Automation Platform (the portal's own account, with a token), "
                          "Report database (reader) (optional: report_reader, for the AD page), Report database (optional: else the writer, warned), "
                          "VMware vCenter (optional: the wall's live VMware read), NetApp ONTAP (optional: the wall's live storage read), ACT model key (optional: Ask ACT)", "", """\
## Ask ACT (docs/PORTAL_ASK_ACT.md). Uses site_act_provider, site_act_models and site_act_urls.
## The portal always removes sensitive identifiers. Set site_act_enabled: false to disable ACT site-wide.
# portal_ask_act_pseudonymize: true
# portal_ask_act_parallel: 4
# portal_ask_act_per_user: 2
# portal_ask_act_max_chars: 120000
# portal_ask_act_timeout: 180
# demands_act_max_chars: 600000
# demands_act_max_tokens: 32768
# demands_act_model_timeout: 600
# demands_act_fields: [Business need, Scope, In scope sites, Out of scope, Dependencies, Target date, Security impact, Stakeholders]
## 1.143.0: 3-way proxy wiring (auto = A include -> B own_nginx -> C manual) with preflight checks (SA-PORTAL-01..29) and auto-rollback.
portal_proxy_mode: auto
## The podman network of STIG Manager's nginx container (docs/SITE_PORTAL.md, step 1: sudo podman ps): the portal joins
## it and sits behind that nginx at /portal/ - its mTLS (the card) says who it is; Way A adds 1 include line with rollback
portal_network: stigman
## The site's execution environment image (any image with Python 3), from your automation hub
portal_image: aap.example.mil/site-ee-all:1
## The folder the report jobs write the pages to, on that server (served read-only at /portal/reports/)
portal_reports_dir: /srv/reports
## The AAP inventory an action's host must be in, and who may decide approvals here (the CN of each card)
portal_inventory: Site hosts
portal_approvers: [DOE.JANE.Q.1234567890]
## Optional access lists. The old names still work. If you set both names, their lists must match.
## For groups, attach LDAP Bind Account and use a group name or DN. Only listed cards count during an AD outage.
# portal_run_groups: ["<run group>"]
# portal_runners: ["<card CN>"]
# portal_approve_groups: ["<approve group>"]
# portal_view_groups: ["<view group>"]
# portal_viewers: ["<card CN>"]
## The address people open
portal_public_url: https://stigman.example.mil/portal/
"""),
    "site_portal_check.yml": ("Site portal - check", "Machine, Red Hat Ansible Automation Platform (the portal's own account, with a token), "
                          "Report database (reader) (optional: report_reader, for the AD page), Report database (optional: else the writer, warned), "
                          "VMware vCenter (optional: the wall's live VMware read), NetApp ONTAP (optional: the wall's live storage read)", "", """\
## Strictly read-only (1.143.0): runs SA-PORTAL-01..29 (Before) and SA-PORTAL-40..48 (After) with zero host mutations.
## Run on a working site first, then on a new site before deploy, and after Way C hand-paste.
# portal_proxy_mode: auto
# portal_network: stigman
# portal_image: aap.example.mil/site-ee-all:1
# portal_reports_dir: /srv/reports
# portal_inventory: Site hosts
"""),
    "site_readiness_check.yml": ("Site - readiness check", "Machine (optional: omitted to run on controller only)", "", """\
## Strictly read-only air-gap readiness check (1.143.0): container images, Ansible collections, DNS, NTP/chrony,
## host CA trust bundle & certs, AD DNS/LDAPS 636, disk space, and offline trap guards (SA-READY-01..10).
# readiness_required_images: [aap.example.mil/site-ee-all:1]
# readiness_extra_images: []
# readiness_dns_names: []
# readiness_cert_paths: []
# readiness_ad_domain: corp.example.mil
# readiness_ad_servers: []
"""),
    "trust_report.yml": ("Trust store report", "Machine", "check_trust", """\
## Only the certificates this list names are looked for (roles/check_trust/vars/main.yml ships the October 2026
## eMudhra set); add your own in check_trust_extra, change a severity in check_trust_severity
# check_trust_severity: {"AAA Certificate Services": warning}
## Removal is OFF: the report only reads. check_trust_remove: true (below) takes the listed certificates out
## of the stores that hold them - run it as Check first (Job type Check: what would go, nothing changed).
## vCenter and the ESXi hosts: the template "VMware - trust store report" (playbooks/vmware_trust_report.yml)
"""),
    "vmware_trust_report.yml": ("VMware - trust store report", "VMware vCenter", "", """\
## vCenter's trusted root store and each ESXi host's trusted CAs, against the trust check's list (the October
## 2026 eMudhra set ships with it; add your own in check_trust_extra, change a severity in check_trust_severity)
# check_trust_extra: []
# check_trust_severity: {"AAA Certificate Services": warning}
## false: vCenter only (the ESXi hosts left out)
# vmware_trust_esxi: true
## Removal is OFF: the report only reads. true: the chain is deleted from vCenter's trusted roots and each ESXi
## host's trusted CA list is replaced without it - run it as Check first (Job type Check: what would go, nothing
## changed). The account needs Certificate Management > Manage. Only certificates at these severities go.
# check_trust_remove: false
# check_trust_remove_severities: [critical, warning]
## false = report only (findings stay green; unreadable vCenters or nothing readable still fails); true = fail on findings
# vm_trust_fail: false
"""),
    "troubleshoot.yml": ("Troubleshoot", "Machine (optional: Report database, for what SolarWinds sees)", "", """\
## ACT (GenAI) reads everything collected and explains the root cause (docs/ADDING_ACT.md)
# use_act: false
"""),
    "vmware_cert_report.yml": ("VMware - certificate report", "VMware vCenter (SQL Server (certificate inventory): optional)", "", ""),
    "vmware_cert_mode_history.yml": ("VMware - certificate mode history", "VMware vCenter (optional: ACT model key with vmware_cert_mode_act)", "", """\
## Optional vCenters to inspect (survey; empty = VMWARE_HOST + vmware_vcenters):
# vmware_cert_mode_vcenters: []
## Lookback window in hours for tasks, events, and vpxd DiagnosticManager logs (default 720 = 30 days):
# vmware_cert_mode_hours: 720
## Optional ACT review card at the end of the report (off by default; needs ACT model key credential):
# vmware_cert_mode_act: false
"""),
    "vmware_cert_renew.yml": ("VMware - certificate renewal", "VMware vCenter, ServiceNow API", "", """\
servicenow_assignment_group: YOUR GROUP NAME   # who gets the incidents (exactly as in ServiceNow)
"""),
    "vmware_cert_request.yml": ("VMware - certificate request", "VMware vCenter (ServiceNow API with vmware_cert_request_servicenow; Windows file share with SMB pending storage or vmware_cert_request_dir)", "", """\
## Exact vCenter/ESXi host names to request a CSR for (survey):
## Run VM - refresh the pick lists for certificate choices. Exact names in Variables still work.
# vmware_cert_request_for: [esx01.example.mil]
## Pending CSR records go to vmware_cert_pending_dir (default: the request share); set it for ServiceNow/email-only runs.
## Maintenance mode before CSR (refuses with SA-VMCERT-05 if running VMs cannot move; never powers off VMs):
# vmware_cert_request_maintenance: true
# vmware_cert_maintenance_vsan_mode: ensureObjectAccessibility
## Outputs (enable at least one): ServiceNow catalog, email recipients, and/or directory/SMB share:
# vmware_cert_request_servicenow: true
# vmware_cert_request_email: []
# vmware_cert_request_dir: ""
## Optional certificate catalog routing and PKI bulk ZIP (survey):
# cert_request_team: []                         # selected ServiceNow assignment groups
# cert_request_one_ritm: true                   # one RITM per selected team
# cert_request_task_wait: 120                   # seconds to wait for catalog tasks
# cert_request_assign_recheck: 10               # seconds before rechecking assignment groups
# cert_request_zip: false
# cert_request_csr_in_work_note: true
## Inventory settings: cert_request_teams and cert_request_team_hosts (docs/CERT_RENEWAL_CATALOG.md).
"""),
    "vmware_cert_install_check.yml": ("VMware - certificate install - check", "VMware vCenter (ServiceNow API with vmware_cert_install_source servicenow; Windows file share with an SMB vmware_cert_install_dir)", "", """\
## The workflow: this job --Run on fail--> Approval --Run on success--> VMware - certificate install - approved
## (docs/VMWARE.md, "Installing the issued certificates"). Reads only; fails on purpose when ready.
## Source from the workflow survey: servicenow (vmware_cert_install_ritm) or directory (vmware_cert_install_dir + vmware_cert_install_for).
## Run VM - refresh the pick lists for certificate choices. Exact names in Variables still work.
# vmware_cert_install_for: [esx01.example.mil]
"""),
    "vmware_cert_install_approved.yml": ("VMware - certificate install - approved", "VMware vCenter (ServiceNow API for work notes)", "", """\
## Only in the workflow, after the approval: the check job hands it vmware_cert_install_plan. Do not tick
## "Prompt on launch" for Variables on this template. Verifies TLS handshake and exits maintenance mode when healthy.
"""),
    "vmware_esxi_ssh_csr.yml": ("VMware - ESXi CSR over SSH", "VMware vCenter, Machine (the ESXi local administrator, root; Windows file share with an SMB vmware_cert_request_dir)", "", """\
## 1.157.0: the CSR made ON each picked ESXi host with its own openssl, over SSH (ESXi 8.0 U3's API ignores a CSR's SAN list):
## the key stays staged on the host; <run>/<host>.csr + request.json + one zip for the PKI on the share. No ServiceNow, no
## maintenance mode. docs/VMWARE.md, "ESXi certificates over SSH". The survey asks the hosts (the same pick list as VMware -
## certificate request), the share, replace, "Turn SSH off when done". Run VM - refresh the pick lists for the choices.
# vmware_cert_request_for: [esx01.example.mil]
# vmware_cert_request_dir: ""
"""),
    "vmware_esxi_ssh_install_check.yml": ("VMware - ESXi certificate install over SSH - check", "VMware vCenter (Windows file share with an SMB vmware_cert_install_dir)", "", """\
## The workflow: this job --Run on fail--> gate --> Approval --Run on success--> VMware - ESXi certificate install over SSH - approved
## (docs/VMWARE.md, "ESXi certificates over SSH"). Reads the share's inbox and vCenter only; fails on purpose when ready.
## The certificates are matched to their hosts by public key against the runs' request.json - never by file name.
# vmware_cert_install_dir: ""
# vmware_esxi_ssh_inbox: inbox
"""),
    "vmware_esxi_ssh_install_approved.yml": ("VMware - ESXi certificate install over SSH - approved", "VMware vCenter, Machine (the ESXi local administrator, root; Windows file share with an SMB vmware_cert_install_dir)", "", """\
## Only in the workflow, after the approval: the check job hands it vmware_esxi_ssh_install_plan. Do not tick "Prompt on
## launch" for Variables on this template. Over SSH: the staged key checked, rui.crt/rui.key backed up and written, hostd
## and vpxa restarted; port 443 and vCenter verified; the backup put back on a failure (SA-VMCERT-29).
"""),
    "pki_bundle_check.yml": ("PKI - DoD bundle check", "none (the email goes through the relay in all.yml)", "", """\
## Weekly: the DoD PKI's CA bundle downloaded, checked and compared with yours (cert_install_ca_bundle, in all.yml);
## a newer one is emailed with the checked .p7b attached - you put it in your repository (docs/CERT_INSTALL.md).
## No way out to the internet from AAP: a proxy, or a copy on a share the execution environment mounts.
# pki_bundle_proxy: http://proxy.yoursite.mil:8080
# pki_bundle_url: /mnt/pki/unclass-certificates_pkcs7_DoD.zip
"""),
    "vm_alarm_act_analysis.yml": ("VM - alarms ACT analysis", "VMware vCenter, ACT model key (optional: Report database, for "
                                  "SolarWinds' alerts)", "", ""),
    "vm_alarm_report.yml": ("VM - alarms report", "VMware vCenter (optional: Report database, for SolarWinds' alerts)", "", ""),
    "vm_ask.yml": ("VM - ask a question", "VMware vCenter, ACT model key", "", """\
## The question comes from the template's survey: a Textarea question whose answer variable is vm_ask_question
## (docs/VM_ASK.md). The job only reads: a question that asks to restart, delete or change anything is refused.
# vm_ask_extra_instructions: "A name with DBV is a database server; ACAS is the scanner team's folder."
"""),
    "vm_capacity_report.yml": ("VM - capacity planning", "VMware vCenter (ACT model key with vm_capacity_act)", "", ""),
    "vm_datastore_report.yml": ("VM - datastore report", "VMware vCenter", "", ""),
    "vm_inventory_report.yml": ("VM - inventory report", "VMware vCenter", "", ""),
    "vm_tools_report.yml": ("VM - VMware Tools inventory", "VMware vCenter (read-only is enough)", "", ""),
    "vm_aria_import.yml": ("VM - import Aria history", "Aria Operations, VMware vCenter, Report database", "", ""),
    "vm_metrics_collect.yml": ("VM - collect performance", "VMware vCenter, Report database", "", ""),
    "vm_rightsizing_report.yml": ("VM - right-sizing report", "VMware vCenter (optional Report database, ACT model key with vm_rightsize_act)", "", ""),
    "vmware_hardware_report.yml": ("VMware - hardware inventory", "VMware vCenter (read-only is enough)", "", ""),
    "vmware_placement_snapshot.yml": ("VMware - VM placement snapshot", "VMware vCenter (read-only is enough), Report database", "", """\
## Schedule it every 60 minutes, Concurrent jobs off (docs/VM_OUTAGE_WATCH.md, "The VMs of a past outage")
## The outage review reads it back for the VMs on a lost datastore or host when the outage began.
"""),
    "vmware_version_report.yml": ("VMware - version report", "VMware vCenter", "", ""),
    "vm_deploy_placement.yml": ("VM - deploy placement change", "VMware vCenter, ServiceNow API", "", """\
## Use the deploy template's settings. The portal supplies these four variables at launch.
# vm_deploy_ticket: CHG0030001
# vm_deploy_checked_job: "4813"
# vm_deploy_placement_by: DOE.JANE.Q.1234567890
# vm_deploy_placement:
#   - {vm_name: vm-app01, vcenter: vc02.corp.example.mil, cluster: SITB0201-CL01, datastore: SITB0201-DS01, folder: Servers/App}
"""),
    "vm_deploy_from_ticket.yml": ("VM - deploy from ServiceNow ticket", "VMware vCenter, ServiceNow API, ACT model key "
                                  "(Red Hat Ansible Automation Platform for no-touch approval or vm_deploy_services inventories)", "", """\
# ---- fill these in first (the CAPITALS) ------------------------------------------------------
vm_deploy_templates: [TEMPLATE-NAME]              # REQUIRED: only these templates are ever deployed
vm_deploy_pxe_templates: [TEMPLATE-NAME]          # empty ones (MECM network boot or a kickstart CD); [] for none
vm_deploy_assignment_group: YOUR GROUP NAME       # only tickets assigned to this group
vm_deploy_name_rules:                             # the VM's name picks the cluster; quotes keep the * safe
  - {match: "*AB01*", cluster: "CLUSTER-1", datacenter: "DATACENTER-1", vcenter: "vcenter1.yoursite.mil"}
  - {match: "*CD02*", cluster: "CLUSTER-2", datacenter: "DATACENTER-2", vcenter: "vcenter2.yoursite.mil"}
                                                  # datacenter / vcenter: only when not the template's own
## VM names: 63 characters by default, and Windows is held to 15 on its own - no vm_deploy_name_regex needed
# vm_deploy_genai: true                           # optional, needs the ACT model key credential: requests in plain words
# vm_deploy_template_catalog:                     # optional: templates GenAI may name, in plain words
#   TEMPLATE-NAME: "Windows Server 2022 (installed over the network by MECM)"
# vm_deploy_services:                             # optional: the survey's "Service" choices - each VM built joins its
#   SERVICE-NAME: {inventory: INVENTORY-NAME, group: GROUP-NAME, note: "WORDS FOR THE VM NOTES"}   # AAP inventory
report_email_to: approvers@yoursite.mil           # the approver reads the plan in this email
"""),
    "vm_created_report.yml": ("VM - VMs created report", "VMware vCenter", "", ""),
    "vm_deploy_inventory.yml": ("VM - deploy settings finder", "VMware vCenter", "", ""),
    "vm_health_report.yml": ("VM - health report", "VMware vCenter", "", ""),
    "vm_log_analysis.yml": ("VM - vCenter log analysis", "VMware vCenter (read-only + Global > Diagnostics), ACT model key", "", ""),
    "vm_outage_watch.yml": ("VM - outage watch", "VMware vCenter (SolarWinds (read-only) for VM maintenance, ACT model key for vm_outage_act, Report database for a "
                            "review's VMs and other sources)", "", """\
## Every 5 to 15 minutes, in a workflow: [VM - outage watch] --Always--> [ServiceNow tickets]; Concurrent jobs off
# vm_watch_window_minutes: 15                    # the schedule's interval
# vm_watch_usage_alarms: [CPU usage, memory usage]  # Whole alarm names (any case; CPU usage / memory usage = the VM and host alarms).
# vm_watch_usage_show_yellow: false              # Include matching yellow alarms as grouped warnings.
# vm_watch_usage_min_minutes: 15                 # Continuous red minutes inside the window.
# vm_watch_probe_port: 0                         # e.g. 22 or 3389: also a TCP connect (needed when ICMP is blocked)
# vm_watch_protect: []                           # e.g. [DC*, SQL*]: a ticket only, never a restart (phase 2)
## The outage review (the time line): launch this job by hand with vm_watch_review: true - see docs/VM_OUTAGE_WATCH.md
# vm_watch_review_hours: 6                       # the review looks back this many hours
# vm_watch_review_object: ""                     # a datastore or host name; empty = every review root
# vm_watch_review_noise: true  # Group usage alarms, gray transitions and short flaps in the review.
# vm_watch_review_noise_alarms: [CPU usage, memory usage, disk usage]  # Alarm name fragments counted as noise (case-insensitive).
# outage_ops_center: "NOC"  # What your site calls its operations center in the outage review.
# outage_escalate_storage: ""  # NOC escalation contact. Empty uses "your storage team".
# outage_escalate_network: ""  # NOC escalation contact. Empty uses "your network team".
# outage_escalate_vmware: ""  # NOC escalation contact. Empty uses "your VMware team".
# outage_escalate_backup: ""  # NOC escalation contact. Empty uses "your backup team".
# outage_aar_appendix_max: 0  # Maximum grouped outage rows in Appendix A (0 includes all).
# vm_watch_review_from: "2026-11-12 01:00"       # an older outage: the window starts here (report_time_zone) ...
# vm_watch_review_to: "2026-11-12 05:00"         # ... and ends here
# vm_watch_review_tickets: [INC0012345]          # a ticket opened by hand, shown too
# vm_watch_timeline: false                       # the report of a normal run without the time line
## ACT's possible causes and fixes on the review (attach the ACT model key credential) - docs/VM_OUTAGE_WATCH.md
# vm_outage_act: true                            # a review only; ACT reads the time line and runs nothing
"""),
    "vm_deploy_poll.yml": ("VM - pick up deploy tickets", "ServiceNow API, Red Hat Ansible Automation Platform", "", """\
vm_deploy_assignment_group: YOUR GROUP NAME       # REQUIRED: only this group's tickets are picked up
# vm_deploy_poll_ticket: ""                       # supplied by EDA only, blank keeps the scan
# vm_deploy_poll_dry_run: true                    # the first week: list what it would start, start nothing
"""),
    "vm_notes.yml": ("VM - notes", "VMware vCenter", "", ""),
    "vm_pick_refresh.yml": ("VM - refresh the pick lists", "VMware vCenter, Red Hat Ansible Automation Platform", "", """\
vm_pick_snapshot_templates: ["VM - delete picked snapshots (workflow)"]   # whose survey lists the snapshots to delete
vm_pick_reboot_templates: ["VM - restart picked VMs (workflow)"]          # whose survey lists the VMs to restart
# vm_pick_cert_request_templates: ["VMware - certificate request"]  # refreshed by default; [] skips the request survey
# vm_pick_cert_install_templates: ["VMware - certificate install - check", "vCenter and ESXi certificate install, with an approval"]
"""),
    "vm_reboot.yml": ("VM - restart", "VMware vCenter", "", ""),
    "vm_resize_check.yml": ("VM - resize - check", "VMware vCenter, Report database (reader), Red Hat Ansible Automation Platform", "", "## Workflow 55 only. See docs/VM_RESIZE.md."),
    "vm_resize_apply.yml": ("VM - resize - apply", "VMware vCenter, Red Hat Ansible Automation Platform", "", "## Workflow 55 only. See docs/VM_RESIZE.md."),
    "vm_reboot_picked.yml": ("VM - restart picked VMs", "VMware vCenter", "", ""),
    "vm_secure_boot_report.yml": ("VM - secure boot report", "VMware vCenter", "", ""),
    "vm_shutdown.yml": ("VM - shut down", "VMware vCenter", "", ""),
    "vm_snapshot.yml": ("VM - snapshot", "VMware vCenter", "", ""),
    "vm_snapshot_cleanup.yml": ("VM - snapshot cleanup", "VMware vCenter", "", ""),
    "vm_snapshot_delete.yml": ("VM - delete snapshot", "VMware vCenter", "", ""),
    "vm_snapshot_delete_picked.yml": ("VM - delete picked snapshots", "VMware vCenter", "", ""),
    "vm_snapshot_report.yml": ("VM - snapshot report", "VMware vCenter", "", ""),
    "vm_vlan.yml": ("VM - change VLAN", "VMware vCenter", "", ""),
    "win_act_install.yml": ("ACT for Windows - install", "Machine (Windows)", "", ""),
    "win_cert_install_approved.yml": ("Windows certificate install - approved", "Machine (Windows), ServiceNow API (for the work notes)", "", ""),
    "win_cert_install_check.yml": ("Windows certificate install - check", "Machine (Windows), ServiceNow API", "", ""),
    "win_cert_report.yml": ("Windows certificate report", "Machine (Windows) (SQL Server (certificate inventory): optional)", "win_check_certs", ""),
    "win_cert_renew_csr.yml": ("Windows certificate renewal - CSRs", "Machine (Windows), ServiceNow API", "win_check_certs", """\
servicenow_assignment_group: YOUR GROUP NAME   # who gets a ticket this job opens (a certificate with no ticket yet)
# cert_renew_servicenow: catalog                # set the PKI item and its answers in inventory
## Optional certificate catalog routing and PKI bulk ZIP (survey):
# cert_request_team: []                         # selected ServiceNow assignment groups
# cert_request_one_ritm: true                   # one RITM per selected team
# cert_request_task_wait: 120                   # seconds to wait for catalog tasks
# cert_request_assign_recheck: 10               # seconds before rechecking assignment groups
# cert_request_zip: false
# cert_request_csr_in_work_note: true
## Inventory settings: cert_request_teams and cert_request_team_hosts (docs/CERT_RENEWAL_CATALOG.md).
"""),
    "win_cert_restore.yml": ("Windows certificate restore", "Machine (Windows)", "", """\
## Which backup - run it with Check (and a Limit) first: it lists them
# win_cert_restore_only: web01              # the newest backup of each certificate whose thumbprint or subject matches
# win_cert_restore_backup: ''               # or one backup, by its folder name
"""),
    "win_connection_test.yml": ("Windows connection test", "Machine (Windows)", "", ""),
    "win_health_check.yml": ("Windows health check", "Machine (Windows) (optional: Report database and SolarWinds (read-only) "
                             "for SolarWinds says)", WIN_CHECKS, ""),
    "win_stig_drift_report.yml": ("Windows STIG drift report", "Machine (Windows), STIG Manager API", "win_check_stig", """\
## Evaluate-STIG on the servers: empty = newest version found across scheduled tasks and Evaluate-STIG* folders
## on the local drives (older copies listed, never deleted). win_check_stig_evaluate_fix_acl: true locks down only
## the chosen Evaluate-STIG folder before running as SYSTEM (false = refuse). Or read checklists already written: auto
# win_check_stig_evaluate: 'C:\\Evaluate-STIG'
# win_check_stig_evaluate_fix_acl: true
# win_check_stig_evaluate_read: auto
## STIG Manager's API (empty: each checklist is compared only with the server's last scan) - the same settings and
## "STIG Manager API" credential as the Linux report
check_stig_stigman_api: https://STIGMAN-SERVER/api
## Each server's collection: set it per group or host in your inventory (empty: every collection the client reads)
# check_stig_stigman_collection: Windows Servers
"""),
    "win_stig_recheck.yml": ("Windows STIG recheck", "Machine (Windows), STIG Manager API", "win_check_stig", """\
## What to check again is read from STIG Manager (the same settings and "STIG Manager API" credential as the drift
## reports): every STIG of the server's asset and of its web site and database assets
check_stig_stigman_api: https://STIGMAN-SERVER/api
## Each server's collection: set it per group or host in your inventory (empty: every collection the client reads)
# check_stig_stigman_collection: Windows Servers
## Evaluate-STIG on the servers, as for the Windows STIG drift report (empty = newest version found;
## win_check_stig_evaluate_fix_acl: true locks down only the chosen Evaluate-STIG folder before running as SYSTEM)
# win_check_stig_evaluate: 'C:\\Evaluate-STIG'
# win_check_stig_evaluate_fix_acl: true
## Only what STIG Manager has Open (default: Open and Not Reviewed)
# check_stig_recheck: [open]
## Until Evaluate-STIG has STIG Manager's STIG revision: write the earlier revision's Not a Finding / Not Applicable
## where the old scan agrees (held back otherwise; each review's comment says it was carried forward)
# check_stig_recheck_carry_forward: true
## Workflow 37's check ("Windows STIG recheck - check") only: what to write to STIG Manager in the report, handed to
## the approval and "STIG Manager - update", the job fails on purpose (NEEDS APPROVAL). This job itself never writes.
# check_stig_update_workflow: true
## 1.83.0, "STIG - drift scan and upload" (its Windows check template sets these): a server with no asset scanned in
## full and planned by the checklist import's planner (the routes); handed on as stigman_update_plan_windows
# check_stig_update_create_assets: true
# check_stig_update_new_by_import: true
# check_stig_update_plan_var: stigman_update_plan_windows
"""),
    "win_trust_report.yml": ("Windows - trust store report", "Machine (Windows)", "win_check_trust", """\
## The trust check's list (roles/check_trust/vars/main.yml ships the October 2026 eMudhra set); add your own in
## check_trust_extra, change a severity in check_trust_severity - the same settings as the Linux report
# check_trust_extra: []
# check_trust_severity: {"AAA Certificate Services": warning}
## Removal is OFF: the report only reads. true: the certificate goes into the Disallowed store and out of the
## store it was in, Java entries are deleted, certifi bundles cut - backups first. Run it as Check first (Job
## type Check: what would go, nothing changed). Only certificates at these severities go.
# check_trust_remove: false
# check_trust_remove_severities: [critical, warning]
"""),
    "win_local_groups.yml": ("Windows - local group members", "Machine (Windows)", "win_local_groups", """\
## 1.122.0 (docs/WINDOWS.md "Local group members"). Read only. Limit: your Windows servers.
## The local groups read (a well-known one by its SID, so any language of Windows; others by name or SID)
# win_local_groups: ["Administrators", "Remote Desktop Users", "Remote Management Users", "Backup Operators", "Server Operators", "Print Operators", "Account Operators"]
## Additional alerts: on fewer than this share of the servers: off (default), auto (80), or a percent
# win_local_groups_usual: "off"
## Percentage of answering servers, inclusive: minimum for the baseline and maximum for Unusual members
# win_local_groups_baseline_pct: 90
# win_local_groups_rare_pct: 10
## The workbook (Approved list, By member, By server, Not read, Suggested baseline); the CSV and JSON of every member are always attached
# report_email_xlsx: true
## The approved members (from approved-list.yml or the page): the job then attaches an Evaluate-STIG answer file per
## STIG and check-local-admins.ps1 - it judges nothing itself
# win_local_groups_approved: {groups: {Administrators: ['{computer}\\Administrator', 'CORP\\Domain Admins']}}
# win_local_groups_approved_by: [{match: 'SRV-SQL*', groups: {Administrators: ['CORP\\SQL-Admins']}}]
"""),
    "win_restart_schedule.yml": ("Windows - schedule a restart", "Machine (Windows), SolarWinds (manage nodes) (optional: the node unmanaged for the restart window), Red Hat Ansible Automation Platform (optional: refuses a second run at once)", "", """\
## docs/WINDOWS.md "Schedule a restart". Limit: the servers (required). Job type: Check first = the plan.
## The survey asks: the time (24-hour HH:MM), only if a reboot is pending (yes/no), the reason, a change number.
# win_restart_time: "22:30"
# win_restart_only_if_pending: false
# win_restart_reason: "Monthly patches"
# win_restart_change: ""
## The time zone of the time (default report_time_zone; empty = the job refuses; UTC is allowed)
# win_restart_time_zone: America/New_York
## SolarWinds: the node unmanaged from 5 minutes before to 10 after (auto: with a solarwinds_manage credential; false: never)
# win_restart_solarwinds: auto
"""),
    "win_restart_cancel.yml": ("Windows - cancel a scheduled restart", "Machine (Windows)", "", """\
## docs/WINDOWS.md "Schedule a restart". Limit: the servers (required). Job type: Check first = what it removes.
## Removes only our restart tasks (name starts with win_restart_task_name) and their files.
"""),
    "java4shell.yml": ("Security - Java4Shell check (Keycloak)", "Machine", "", """\
## 1.91.0 (docs/JAVA4SHELL.md). Limit: the Keycloak host(s). Reads only, unless:
## j4s_fix: add -XX:-UseBASE64Intrinsics to the Keycloak service in the compose file (a backup beside it) - run as Check first to preview
# j4s_fix: false
## j4s_restart: recreate the Keycloak service (--no-deps), then read the flag live - logins pause about a minute
# j4s_restart: false
## where the compose file is, and the Keycloak service's name in it (empty: each service whose image has "keycloak")
# j4s_compose_file: /podman/stigman/docker-compose.yml
# j4s_service: ""
## rootless podman: the user that runs the containers; Keycloak started by systemd: your restart command
# j4s_engine_user: ""
# j4s_restart_cmd: ""
"""),
    "tmp_cleanup.yml": ("Linux - tmp cleanup", "Machine", "", """\
## In workflow 42 it cleans what the disk space report planned, after the approval (nothing to set). On its own: Limit
## the hosts, run it as Check first, then with tmp_cleanup_confirm: true
# tmp_cleanup_confirm: false
"""),
    "win_patch.yml": ("Windows patch", "Machine (Windows)", "", ""),
    "win_troubleshoot.yml": ("Windows troubleshoot", "Machine (Windows) (optional: Report database, for what SolarWinds sees)", "", ""),
}

# a setting named in a file every VMware job shares, but read by one playbook only
ONLY = {"vm_snapshot_cleanup_email_only_if_deleted": ("vm_snapshot_cleanup.yml",),
        "disk_report_warn_pct": ("disk_report.yml",), "disk_report_crit_pct": ("disk_report.yml",), "disk_report_all": ("disk_report.yml",),
        # the pick lists: the refresh names the answers' variables (its questions), the pick jobs read them
        "vm_snapshot_picks": ("vm_snapshot_delete_picked.yml",), "vm_reboot_picks": ("vm_reboot_picked.yml",),
        "vm_pick_max_choices": ("vm_pick_refresh.yml",),
        "vm_pick_cert_request_templates": ("vm_pick_refresh.yml",),
        "vm_pick_cert_install_templates": ("vm_pick_refresh.yml",),
        "sw_pick_templates": ("solarwinds_pick_refresh.yml",),
        "sw_pick_question": ("solarwinds_pick_refresh.yml",),
        "sw_pick_where_names": ("solarwinds_pick_refresh.yml",),
        "sw_pick_max": ("solarwinds_pick_refresh.yml",),
        "sw_pick_timeout": ("solarwinds_pick_refresh.yml",),
        "sw_pick_aap_ca_path": ("solarwinds_pick_refresh.yml",),
        "vmware_trust_esxi": ("vmware_trust_report.yml",),
        "vm_trust_fail": ("vmware_trust_report.yml",),
        "cert_report_discover": ("cert_report.yml", "cert_renew_csr.yml"),
        # a job variable in a shared role's file: the lines to fill in of the templates that read it have it
        "use_act": (),
        # one launch only - a template that keeps it would replace the secrets on every deploy
        "stigman_replace_secrets": ()}
# 1.97.0: SolarWinds in a report (roles/solarwinds_report) - site_findings' report step has it, but only the health checks
# and troubleshoot ask for it (_swr_mode), and the VMware alarms reports
ONLY.update(dict((k, ("health_check.yml", "win_health_check.yml", "troubleshoot.yml", "win_troubleshoot.yml", "vm_alarm_report.yml",
                      "vm_alarm_act_analysis.yml"))
                 for k in ("solarwinds_report", "solarwinds_report_skip_hosts", "solarwinds_report_volume_pct",
                           "solarwinds_report_volume_critical_pct", "solarwinds_report_event_hours")))
ONLY.update(dict((k, ("health_check.yml", "win_health_check.yml")) for k in (
    "solarwinds_report_syslog", "solarwinds_report_syslog_hours", "solarwinds_report_syslog_levels", "solarwinds_report_syslog_max_rows",
    "solarwinds_report_timeout")))
ONLY["solarwinds_report_events_shown"] = ("troubleshoot.yml", "win_troubleshoot.yml")
ONLY["solarwinds_db_max_age"] = ("ad_health_report.yml", "solarwinds_snapshot.yml", "health_check.yml", "win_health_check.yml",
                                 "troubleshoot.yml", "win_troubleshoot.yml", "vm_alarm_report.yml", "vm_alarm_act_analysis.yml")

# a setting a job reads in one task file only: what it is for THERE, in place of the role's general words
# (name -> (the one task file, the words))
for setting in ("cert_request_team_hosts", "cert_request_one_ritm", "cert_request_task_wait", "cert_request_assign_recheck", "cert_request_csr_in_work_note"):
    ONLY[setting] = ("cert_renew_csr.yml", "win_cert_renew_csr.yml", "vmware_cert_request.yml")
ONLY["vmware_cert_request_san"] = ("vmware_cert_request.yml", "vmware_cert_renew.yml", "vmware_esxi_ssh_csr.yml")

NARROW = {"vmware_vcenters": ("protected_check.yml",
                              "Several vCenters: this job acts on the credential's vCenter only. The list is used here "
                              "only by the protected-name check (vmware_protected_check), which also reads the VM names "
                              "of these vCenters (names, or name:port, same account) before it says that a protected "
                              "name matches no VM. docs/VMWARE.md, \"Several vCenters\". e.g. "
                              "[vc01.yoursite.mil, vc02.yoursite.mil]")}

INCLUDE_ROLE = re.compile(r"(?:include_role|import_role):\s*\n((?:[ \t]+\S.*\n?){1,4})")
ROLE_NAME = re.compile(r"^\s*name:\s*[\"']?([^\"'\s]+)", re.M)
TASKS_FROM = re.compile(r"^\s*tasks_from:\s*[\"']?([^\"'\s]+)", re.M)
INCLUDE_TASKS = re.compile(r"(?:include_tasks|import_tasks):\s*(?:(?:\{\s*)?file:\s*)?[\"']?([A-Za-z0-9_./-]+\.yml)")
ROLES_LIST = re.compile(r"^\s*-\s*(?:role:\s*)?([a-z][a-z0-9_]*)\s*$", re.M)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def role_files(role, tasks_from, seen, checks):
    """Follow one role entry point: its task file, the files it includes, the role's templates and its vars
    (vars/main.yml is loaded with the role: a setting read only there is read by the playbook)."""
    if "{{" in role:
        found = []
        for r in sorted(glob.glob(os.path.join(ROOT, "roles", checks))) if checks else []:
            found += role_files(os.path.basename(r), None, seen, checks)
        return found
    tdir = os.path.join(ROOT, "roles", role, "tasks")
    path = os.path.join(tdir, tasks_from or "main.yml")
    if not os.path.isfile(path):
        path = os.path.join(tdir, (tasks_from or "main") + ".yml")
    found = []
    extra = sorted(glob.glob(os.path.join(ROOT, "roles", role, "templates", "*"))) + \
        sorted(glob.glob(os.path.join(ROOT, "roles", role, "vars", "main.yml")))
    for p in [path] + extra:
        if os.path.isfile(p) and p not in seen:
            seen.add(p)
            found.append((p, role))
            if p.endswith(".yml"):
                found += follow(read(p), role, seen, checks)
    return found


def follow(text, role, seen, checks):
    found = []
    for m in INCLUDE_ROLE.finditer(text):
        block = m.group(1)
        name = ROLE_NAME.search(block)
        tf = TASKS_FROM.search(block)
        if name:
            line = re.search(r"^\s*tasks_from:.*$", block, re.M)
            picked = re.findall(r"'([A-Za-z0-9_./-]+\.yml)'", line.group(0)) if tf and tf.group(1).startswith("{{") else []
            # tasks_from: "{{ 'a.yml' if ... else 'b.yml' }}" - either may run: both are read
            for t in picked or [tf.group(1) if tf else None]:
                found += role_files(name.group(1), t, seen, checks)
    for m in INCLUDE_TASKS.finditer(text):
        # Keep the portal's controller-side ACT and report settings out of the triage template.
        if (role, m.group(1)) == ("portal_triage", "side.yml"):
            continue
        if role:
            found += role_files(role, m.group(1), seen, checks)
    return found


def playbook_files(name, checks):
    path = os.path.join(ROOT, "playbooks", name)
    text = read(path)
    seen = {path}
    found = [(path, None)]
    roles_block = re.search(r"^\s*roles:\s*\n((?:\s+-.*\n)+)", text, re.M)
    if roles_block:
        for m in ROLES_LIST.finditer(roles_block.group(1)):
            found += role_files(m.group(1), None, seen, checks)
    found += follow(text, None, seen, checks)
    return found


def all_settings():
    """name -> {role, lines (the setting as written in its defaults file), doc}"""
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "roles", "*", "defaults", "main.yml"))):
        role = os.path.basename(os.path.dirname(os.path.dirname(path)))
        docs = {s["name"]: s["doc"] for s in ref.parse_defaults(path)[1]}
        lines = read(path).splitlines()
        for i, line in enumerate(lines):
            m = ref.KEY.match(line)
            if not m or m.group(1) not in docs:
                continue
            value, _ = ref.strip_inline_comment(m.group(2) or "")
            raw = [("%s: %s" % (m.group(1), value)).rstrip()]
            j = i + 1
            while j < len(lines) and lines[j].strip() and (lines[j].startswith((" ", "\t", "- "))):
                if not lines[j].lstrip().startswith("#"):
                    raw.append(lines[j].rstrip())
                j += 1
            out[m.group(1)] = {"role": role, "lines": raw, "doc": docs[m.group(1)]}
    return out


WORDS = re.compile(r"[A-Za-z0-9_]+")


def words(text):
    """The whole words of a text: a setting's name is used where it is one of them (not part of a longer name)."""
    return set(WORDS.findall(text))


def used_settings(playbook, files, settings):
    # comments do not count: "see vm_alarm_act_model_timeout" is not a use
    text = "\n".join(line for p, _ in files for line in read(p).splitlines() if not line.lstrip().startswith("#"))
    mine = {n for n in settings if playbook in ONLY.get(n, (playbook,))}
    used = mine & words(text)
    while True:   # a default made of another setting ({{ site_act_model_timeout }}) brings that one too
        more = {n for u in used for n in mine & words("\n".join(settings[u]["lines"])) if n not in used}
        if not more:
            return used
        used |= more


def narrow(name, files):
    """The words of NARROW when the one task file is the only file of this job that reads the setting."""
    if name not in NARROW:
        return None
    readers = {os.path.basename(p) for p, _ in files
               if name in words("\n".join(line for line in read(p).splitlines() if not line.lstrip().startswith("#")))}
    return NARROW[name][1] if readers == {NARROW[name][0]} else None


def comment(text, indent="## "):
    text = re.sub(r"\s+", " ", text).strip()
    return [indent + t for t in textwrap.wrap(text, WIDTH - len(indent))] if text else []


def render(playbook, settings):
    name, creds, checks, starter = TEMPLATES[playbook]
    files = playbook_files(playbook, checks)
    used = used_settings(playbook, files, settings)
    roles = []
    for _, r in files:
        if r and r not in roles:
            roles.append(r)
    for n in sorted(used):
        if settings[n]["role"] not in roles:
            roles.append(settings[n]["role"])
    roles = [r for r in roles if r not in SHARED] + [r for r in SHARED if r in roles]
    # a setting the lines to fill in already have is not repeated below (the same key twice is an error)
    used -= set(re.findall(r"^(?:# )?([a-z][a-z0-9_]*):", starter, re.M))
    rule = "# " + "=" * (WIDTH - 2)
    out = [rule,
           '# Variables for the job template "%s"' % name,
           "#   playbook:    playbooks/%s" % playbook,
           "#   credentials: %s" % creds,
           "#",
           "# HOW TO USE: copy this file into the template's Variables box (YAML selected).",
           '#   - A setting starting with "# " is switched off. To use it, delete the "# " in front of its',
           "#     line (and of the indented lines under it), then change the value. Lines starting with",
           '#     "## " say what the setting below them does.',
           "#   - Switch on only what you change: a value here beats the same setting everywhere else,",
           "#     including playbooks/group_vars/all.yml. The values shown are the defaults.",
           "#   - The settings under \"usually in all.yml\" apply to every job: set them once there.",
           "#   - Every setting, in full: docs/VARIABLES_REFERENCE.md (the Settings Reference PDF).",
           "# GENERATED by scripts/gen_template_vars.py from roles/*/defaults/main.yml - do not edit here.",
           rule,
           "---"]
    if starter:
        out += starter.rstrip("\n").splitlines() + [""]
    for role in roles:
        names = [n for n in settings if settings[n]["role"] == role and n in used]
        if not names:
            continue
        title = "%s%s" % (role, " - usually in all.yml" if role in SHARED else "")
        out.append("# ---- %s %s" % (title, "-" * max(3, WIDTH - 8 - len(title))))
        for n in names:
            s = settings[n]
            out += comment(narrow(n, files) or " ".join(d for d in s["doc"] if d.strip()))
            out += ["# " + line for line in s["lines"]]
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def index():
    out = ["# Variables for each job template",
           "",
           "<!-- GENERATED by scripts/gen_template_vars.py. Do not edit by hand. -->",
           "",
           "One file per job template: the settings its playbook reads, each switched off (`# ` in front),",
           "with its default and what it does. Copy a file into the template's **Variables** box (YAML",
           "selected), delete the `# ` in front of the settings you change, and change their values.",
           "",
           "Only switch on what you change: a template's Variables beat the same setting everywhere else,",
           "including `playbooks/group_vars/all.yml`. Settings marked *usually in all.yml* (email, ACT,",
           "the checks' common settings) apply to every job: set them once in `all.yml`.",
           "",
           "| Job template | Playbook | File |",
           "|---|---|---|"]
    for pb in sorted(TEMPLATES, key=lambda p: TEMPLATES[p][0].lower()):
        stem = pb[:-4]
        out.append("| %s | `playbooks/%s` | [%s.yml](%s.yml) |" % (TEMPLATES[pb][0], pb, stem, stem))
    return "\n".join(out) + "\n"


def wanted():
    settings = all_settings()
    files = {os.path.join(OUT, pb[:-4] + ".yml"): render(pb, settings) for pb in TEMPLATES}
    files[os.path.join(OUT, "README.md")] = index()
    return files


def main(argv):
    if any(a in ("-h", "--help") for a in argv):
        print(__doc__)
        return 0
    unknown = [a for a in argv if a != "--check"]
    if unknown:
        sys.stderr.write("unknown argument(s): %s (only --check)\n" % " ".join(unknown))
        return 2
    missing = sorted(set(os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "playbooks", "*.yml"))) - set(TEMPLATES))
    if missing:
        sys.stderr.write("playbooks without an entry in TEMPLATES: %s\n" % ", ".join(missing))
        return 1
    files = wanted()
    if "--check" in argv:
        stale = [os.path.relpath(p, ROOT) for p, text in files.items()
                 if not os.path.exists(p) or read(p) != text]
        extra = [os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(OUT, "*")) if p not in files]
        if stale or extra:
            sys.stderr.write("aap/extra_vars is out of date (%s). Run: python scripts/gen_template_vars.py\n"
                             % ", ".join(stale + extra))
            return 1
        print("aap/extra_vars is up to date (%d templates)" % len(TEMPLATES))
        return 0
    os.makedirs(OUT, exist_ok=True)
    for p, text in files.items():
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    print("wrote %d files in %s" % (len(files), os.path.relpath(OUT, ROOT)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
