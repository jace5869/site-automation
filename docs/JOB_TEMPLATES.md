# Every job template: what it is, and where its how-to is

One line for each playbook in `playbooks/`, under the name the docs give its job template. Each line
says what kind of job it is and links to its how-to.

**Every template starts the same way**: **Project** this repository, the **Playbook**, an
**Inventory**, an **Execution environment**, the **Credentials**. Its **Variables** come from its own
file in [`aap/extra_vars/`](../aap/extra_vars/README.md): the file's first lines name the template, the
playbook and the credentials. Copy the file into the template's Variables box and switch on only what
you change ([SETUP_AAP.md](SETUP_AAP.md#step-9-the-other-job-templates)).

**The kinds.**
- **Report**: runs, reports, emails and publishes. Its how-to is its settings file; the linked
  section says what to schedule and what the report shows.
- **On demand**: a person launches it, with a Limit or a survey.
- **Workflow step**: it is one step of a workflow and hands results to the next step (the table
  [What one job hands to the next](#what-one-job-hands-to-the-next)).
- **After an approval**: the step after an approval. It does exactly what was approved, and nothing
  when launched on its own.
- **Watch**: on a schedule, often every few minutes.
- **Setup or test**: run once, or after a change, to set something up or to prove a connection.

**`keep_attached: <kind>`** in a line: *AAP - set up job templates* never takes a credential of that kind's type off a
template that has one, and never puts the mapped one in its place - even with `aap_templates_overwrite: true`. Its output
says *kept*. A new template gets the mapped one. The site portal's templates keep the portal's own AAP credential this
way (*AAP - site portal*, attached by *AAP - set up credentials*).

## Linux servers

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Health check | `playbooks/health_check.yml` | Workflow step | [SETUP_AAP.md](SETUP_AAP.md#step-6-the-first-job-template-health-check), the checks: [RUNBOOKS.md](RUNBOOKS.md#health-check-playbookshealth_checkyml), workflows 1-5: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#linux-workflows) |
| Troubleshoot | `playbooks/troubleshoot.yml` | On demand | [SETUP_AAP.md](SETUP_AAP.md#troubleshoot), workflow 9: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#9-investigate-a-host-on-demand) |
| Patch hosts | `playbooks/patch_hosts.yml` | Workflow step | [SETUP_AAP.md](SETUP_AAP.md#patch-hosts), workflows 3 and 4: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#3-patch-with-checks) |
| Patch hosts (dry run) | `playbooks/patch_hosts.yml` (`site_dry_run_only: true`: refused unless Check) | Workflow step: always Check (Job type on the template), the dry run before workflow 4's approval | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#4-patch-with-a-dry-run-first) |
| Linux - disk space report | `playbooks/disk_report.yml` | Report | [DISK_SPACE.md](DISK_SPACE.md#set-it-up), workflow 42: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#42-disk-space-and-the-tmp-cleanup-with-an-approval) |
| Linux - before and after | `playbooks/linux_before_after.yml` | On demand, Check first | [BEFORE_AFTER.md](BEFORE_AFTER.md) |
| Linux - join IdM | `playbooks/linux_idm_join.yml` | On request, Check first | [IDM_JOIN.md](IDM_JOIN.md) |
| Linux - software inventory | `playbooks/linux_sw_inventory.yml` | Report (nightly, 02:00) | [LINUX_SW_INVENTORY.md](LINUX_SW_INVENTORY.md#set-it-up) |
| Linux - tmp cleanup | `playbooks/tmp_cleanup.yml` | After an approval (on its own: Check, then `tmp_cleanup_confirm`) | [DISK_SPACE.md](DISK_SPACE.md#what-the-cleanup-deletes) |
| ACT - find and replace old copies | `playbooks/act_old_copies.yml` | Change (Check first); optionally installs missing ACT and links missing/dangling paths (`site_act_install`); every job that can run ACT on a host checks old copies too | [ADDING_ACT.md](ADDING_ACT.md#old-copies-of-act) |
| Apply approved ACT fix | `playbooks/act_fix_approved.yml` | After an approval | [SETUP_AAP.md](SETUP_AAP.md#apply-approved-act-fix), workflow 5: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#5-fix-with-approval-act) |
| Database health - MariaDB / MySQL | `playbooks/database_health.yml` | Watch | [MARIADB.md](MARIADB.md#the-short-version), workflow 8: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#8-database-watch-mariadb-and-mysql-hourly) |
| Service watch - check | `playbooks/service_watch.yml` | Workflow step | [SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md#part-5-aap-setup), the workflow: [Part 6](SERVICE_WATCH_DEMO.md#part-6-the-workflow) |
| Service watch - check (approval only) | `playbooks/service_watch.yml` (`watch_mode: approval`; workflow 10's look after the deploy - it never fixes) | Workflow step | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#10-stig-manager-deploy-with-checks) |
| Service watch - apply approved fix | `playbooks/service_fix_approved.yml` | After an approval | [SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md#part-7-approving-a-fix) |
| POA&M status | `playbooks/poam_status.yml` | Report | [SETUP_AAP.md](SETUP_AAP.md#poam-status), [RUNBOOKS.md](RUNBOOKS.md#poam-status-playbookspoam_statusyml) |
| STIG drift report | `playbooks/stig_drift_report.yml` | Report | [STIG_DRIFT.md](STIG_DRIFT.md#setting-it-up), workflow 33: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#33-stig-drift-weekly) |
| Windows STIG drift report | `playbooks/win_stig_drift_report.yml` | Report | [STIG_DRIFT.md](STIG_DRIFT.md#windows-servers) |
| STIG recheck | `playbooks/stig_recheck.yml` | Report | [STIG_DRIFT.md](STIG_DRIFT.md#the-stig-recheck) |
| Windows STIG recheck | `playbooks/win_stig_recheck.yml` | Report | [STIG_DRIFT.md](STIG_DRIFT.md#the-stig-recheck) |
| STIG - full scan - Linux check | `playbooks/stig_full_scan.yml` `check_stig_update_workflow: true` | Workflow step (reads only), the first check of *STIG - full scan and upload* | [STIG_JOBS.md](STIG_JOBS.md) |
| STIG - full scan - Windows check | `playbooks/win_stig_full_scan.yml` `check_stig_update_workflow: true` `check_stig_update_plan_var: stigman_update_plan_windows` | Workflow step (reads only), the second check of *STIG - full scan and upload* | [STIG_JOBS.md](STIG_JOBS.md) |
| STIG - drift scan - Linux check | `playbooks/stig_recheck.yml` `check_stig_update_workflow: true` `check_stig_update_create_assets: true` `check_stig_update_new_by_import: true` | Workflow step (reads only), the first check of *STIG - drift scan and upload* | [STIG_JOBS.md](STIG_JOBS.md) |
| STIG - drift scan - Windows check | `playbooks/win_stig_recheck.yml` `check_stig_update_workflow: true` `check_stig_update_create_assets: true` `check_stig_update_new_by_import: true` `check_stig_update_plan_var: stigman_update_plan_windows` | Workflow step (reads only), the second check of *STIG - drift scan and upload* | [STIG_JOBS.md](STIG_JOBS.md) |
| STIG - answer file generator | `playbooks/stig_answer_keys.yml` | Report (reads only; writes nothing anywhere); Linux hosts, Windows Server 2019, 2022 and 2025 hosts | [STIG_ANSWER_KEYS.md](STIG_ANSWER_KEYS.md), [STIG_JOBS.md](STIG_JOBS.md) |
| STIG answer keys - try my answer file | `playbooks/stig_answer_keys_try.yml` | Report (writes nothing anywhere); your answer files on test hosts | [STIG_ANSWER_KEYS.md](STIG_ANSWER_KEYS.md) |
| Triage - Windows target check | `playbooks/triage_windows_target.yml` | Workflow 44 checks the target in the Windows inventory on the controller | [Workflow 44](WORKFLOWS_AND_SCHEDULES.md#44-act---triage-finding-on-demand-from-the-site-portal) |
| ACT - triage finding | `playbooks/act_triage_finding.yml` | Report (reads only), only as workflow 44's step; a second template with `portal_triage_os: windows` | [SITE_PORTAL.md](SITE_PORTAL.md#aap-workflows), workflow 44: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#44-act---triage-finding-on-demand-from-the-site-portal) |
| Linux - volume layout check | `playbooks/lvm_layout.yml` | Report (reads only) | [LVM_GROW.md](LVM_GROW.md) |
| Linux - grow volume | `playbooks/lvm_grow.yml` | Change after approval in workflow 54 | [LVM_GROW.md](LVM_GROW.md) |
| Disk - plan a clean up | `playbooks/disk_cleanup_plan.yml` | Report (reads only), only as workflow 49's first step | [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd), workflow 49: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#49-disk---clean-up-one-full-filesystem-from-the-site-portal) |
| Disk - clean up one mount | `playbooks/disk_cleanup.yml` | Change (approved cleanup on one Linux mount), only as workflow 49's step after the approval | [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd), workflow 49: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#49-disk---clean-up-one-full-filesystem-from-the-site-portal) |
| Service - restart | `playbooks/service_restart.yml` | Report (look) and change (restart); four templates, only as workflow 50's steps | [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd), workflow 50: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#50-service---restart-one-service-from-the-site-portal) |
| fapolicyd - allow this | `playbooks/fapolicyd_allow.yml` | Report (check) and change (approved); two templates, only as workflow 51's steps | [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd), workflow 51: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#51-fapolicyd---allow-one-denial-from-the-site-portal) |
| Disk - space request | `playbooks/disk_space_request.yml` | Report (reads only; sends nothing) | [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd) |
| Site portal - open ticket | `playbooks/portal_open_ticket.yml` | Report (a draft; sends nothing unless `portal_ticket_mode: live`) | [SITE_PORTAL.md](SITE_PORTAL.md#open-ticket) |
| STIG - recheck one finding | `playbooks/stig_finding_recheck.yml` | Report (reads only), only as workflow 46's, 47's and 48's step | [SITE_PORTAL.md](SITE_PORTAL.md#stig-actions), workflow 46: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#46-stig---recheck-and-update-stig-manager-on-demand-from-the-site-portal) |
| Windows STIG - recheck one finding | `playbooks/win_stig_finding_recheck.yml` | Report (reads only), only as workflow 46's step | [SITE_PORTAL.md](SITE_PORTAL.md#stig-actions) |
| STIG - fix one rule | `playbooks/stig_fix_rule.yml` | Report (reads only; ACT proposes), only as workflow 47's first step | [SITE_PORTAL.md](SITE_PORTAL.md#fix-one-rule-workflow-47), workflow 47: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#47-stig---fix-one-rule-on-demand-from-the-site-portal) |
| STIG - fix one rule - apply | `playbooks/stig_fix_apply.yml` | Change, only as workflow 47's step after the approval (Check: lists the commands) | [SITE_PORTAL.md](SITE_PORTAL.md#fix-one-rule-workflow-47) |
| Evaluate-STIG - update | `playbooks/evaluate_stig_update.yml` | Change (Check first) | [EVALUATE_STIG_UPDATE.md](EVALUATE_STIG_UPDATE.md) |
| STIG Manager - update | `playbooks/stigman_update.yml` | Change (STIG Manager's reviews), only as workflow 37's (and 40's) step after the approval | [STIG_DRIFT.md](STIG_DRIFT.md#updating-stig-manager-with-an-approval) |
| Workflow end - nothing to approve | `playbooks/workflow_end.yml` | Workflow step (localhost, no credential) that ends green when the mail relay plan has no changes | [MAIL_RELAY.md](MAIL_RELAY.md#set-it-up-once) |
| Workflow gate - has a plan | `playbooks/workflow_gate.yml` | Workflow step (reads only, no credential): between a check and its approval, on only when the check handed on a plan (`workflow_gate_var`) | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#the-gate-the-approval-only-when-the-check-has-a-plan-1670) |
| STIG Manager - import checklists | `playbooks/stigman_ckl_import.yml` | Report (reads only); workflow 40's check; on a schedule as STIG Manager Watcher (`stigman_ckl_import_auto`: writes); the STIG compliance scorecard (survey `stigman_ckl_import_mode`) | [CKL_IMPORT.md](CKL_IMPORT.md) |
| STIG Manager - health | `playbooks/stigman_health.yml` | Watch (daily, or after a change) | [STIGMAN_HEALTH.md](STIGMAN_HEALTH.md#set-it-up) |
| STIG Manager - availability | `playbooks/stigman_availability.yml` | Watch (every 5 to 15 minutes) | [STIGMAN_HEALTH.md](STIGMAN_HEALTH.md#set-it-up), [AVAILABILITY.md](AVAILABILITY.md) |
| STIG Manager - deploy | `playbooks/stigman_deploy.yml` | Setup or test | workflow 10: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#10-stig-manager-deploy-with-checks) |
| STIG Manager - deploy (dry run) | `playbooks/stigman_deploy.yml` (`site_dry_run_only: true`: refused unless Check) | Workflow step: always Check, with Show changes, before workflow 10's approval | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#10-stig-manager-deploy-with-checks) |
| Network performance report | `playbooks/net_perf_report.yml` | Report | [NETWORK_PERF.md](NETWORK_PERF.md#set-it-up), workflow 34: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#34-network-performance-hourly) |
| Log analysis | `playbooks/log_analysis.yml` | On demand | [LOG_ANALYSIS.md](LOG_ANALYSIS.md#set-it-up-in-aap) |
| fapolicyd denials | `playbooks/fapolicyd_denials.yml` | Report | [RUNBOOKS.md](RUNBOOKS.md#fapolicyd-denials-playbooksfapolicyd_denialsyml) |
| Linux - auditd tuning | `playbooks/auditd_tuning.yml` | Report; with approved changes, a change (the audit configuration; never a reboot) | [RUNBOOKS.md](RUNBOOKS.md#auditd-tuning-playbooksauditd_tuningyml) |
| Linux - auditd tuning - check | `playbooks/auditd_tuning.yml` (`auditd_tuning_workflow: true`; the workflow's first step) | Workflow step | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#52-auditd-tuning-with-an-approval) |
| fapolicyd | `playbooks/fapolicyd.yml` | Report; with approved changes, a change; workflow 36 (as *fapolicyd - check* and *fapolicyd - approved*) | [RUNBOOKS.md](RUNBOOKS.md#fapolicyd-playbooksfapolicydyml), [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#36-fapolicyd-with-an-approval-daily) |
| fapolicyd - check | `playbooks/fapolicyd.yml` (`fapolicyd_workflow: true`, `fapolicyd_since: yesterday`; workflow 36's first step) | Workflow step | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#36-fapolicyd-with-an-approval-daily) |
| fapolicyd - approved | `playbooks/fapolicyd.yml` (`fapolicyd_plan_only: true`: only what this workflow run approved; `fapolicyd_since: yesterday`: the window the check read) | After an approval (workflow 36: the check's plan) | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#36-fapolicyd-with-an-approval-daily) |
| Security - Java4Shell check (Keycloak) | `playbooks/java4shell.yml` | Report (reads only; preview the fix as Check first); with `j4s_fix`, a change (the compose file; Keycloak recreated only with `j4s_restart`) | [JAVA4SHELL.md](JAVA4SHELL.md) |

## Windows servers

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Windows connection test | `playbooks/win_connection_test.yml` | Setup or test | [WINDOWS.md](WINDOWS.md#step-5-test-the-connection) |
| Windows health check | `playbooks/win_health_check.yml` | Workflow step | [WINDOWS.md](WINDOWS.md#windows-health-check), workflows 12 and 13: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#windows-workflows) |
| Windows troubleshoot | `playbooks/win_troubleshoot.yml` | On demand | [WINDOWS.md](WINDOWS.md#windows-troubleshoot) |
| Windows patch | `playbooks/win_patch.yml` | Workflow step | [WINDOWS.md](WINDOWS.md#patching-through-software-center), workflow 14: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#14-windows-patch-with-a-dry-run-first) |
| Windows patch (dry run) | `playbooks/win_patch.yml` (`site_dry_run_only: true`: refused unless Check) | Workflow step: always Check, before workflow 14's approval | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#14-windows-patch-with-a-dry-run-first) |
| ACT for Windows - install | `playbooks/win_act_install.yml` | Setup or test | [WINDOWS.md](WINDOWS.md#act-on-the-servers-cprogramdataact), workflow 15: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#15-act-for-windows-rollout) |
| ACT for Windows - install (dry run) | `playbooks/win_act_install.yml` (`site_dry_run_only: true`: refused unless Check) | Workflow step: always Check, before workflow 15's approval | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#15-act-for-windows-rollout) |
| Active Directory health report | `playbooks/ad_health_report.yml` | Report | [ACTIVE_DIRECTORY.md](ACTIVE_DIRECTORY.md#set-it-up) |
| Active Directory - account lockout | `playbooks/ad_lockout.yml` | On demand | [ACTIVE_DIRECTORY.md](ACTIVE_DIRECTORY.md#set-it-up-for-the-service-desk) |

## Certificates and trust stores

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Certificate report | `playbooks/cert_report.yml` | Workflow step | [SETUP_AAP.md](SETUP_AAP.md#certificate-report), workflow 7: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#7-certificate-watch-daily) |
| Certificate renewal - CSRs | `playbooks/cert_renew_csr.yml` | Workflow step | [SETUP_AAP.md](SETUP_AAP.md#certificate-renewal---csrs), [RUNBOOKS.md](RUNBOOKS.md#certificate-renewal-the-csrs-playbookscert_renew_csryml), with the PKI's catalog item: [CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md#step-4---the-renewals) |
| Certificate install - check | `playbooks/cert_install_check.yml` | Workflow step | [CERT_INSTALL.md](CERT_INSTALL.md#setting-it-up), workflow 29: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#29-certificate-install-with-an-approval-daily) |
| Certificate install - approved | `playbooks/cert_install_approved.yml` | After an approval | [CERT_INSTALL.md](CERT_INSTALL.md#the-approved-install-after-the-approval) |
| Certificate restore | `playbooks/cert_restore.yml` | On demand | [CERT_INSTALL.md](CERT_INSTALL.md#put-the-old-certificate-back) |
| Windows certificate report | `playbooks/win_cert_report.yml` | Workflow step | [WINDOWS.md](WINDOWS.md#windows-certificate-report), workflow 13: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#13-windows-weekly-compliance) |
| Windows certificate renewal - CSRs | `playbooks/win_cert_renew_csr.yml` | Workflow step | [WINDOWS.md](WINDOWS.md#windows-certificate-renewal---csrs) |
| Windows certificate install - check | `playbooks/win_cert_install_check.yml` | Workflow step | [CERT_INSTALL.md](CERT_INSTALL.md#setting-it-up) |
| Windows certificate install - approved | `playbooks/win_cert_install_approved.yml` | After an approval | [CERT_INSTALL.md](CERT_INSTALL.md#the-approved-install-after-the-approval) |
| Windows certificate restore | `playbooks/win_cert_restore.yml` | On demand | [CERT_INSTALL.md](CERT_INSTALL.md#put-the-old-certificate-back) |
| Trust store report | `playbooks/trust_report.yml` | Report | [TRUST_STORES.md](TRUST_STORES.md#set-it-up) |
| Windows - trust store report | `playbooks/win_trust_report.yml` | Report | [TRUST_STORES.md](TRUST_STORES.md#set-it-up) |
| Windows - local group members | `playbooks/win_local_groups.yml` | Report | [WINDOWS.md](WINDOWS.md#local-group-members) |
| Windows - schedule a restart | `playbooks/win_restart_schedule.yml` | On demand (Check first = the plan) | [WINDOWS.md](WINDOWS.md#schedule-a-restart) |
| Windows - cancel a scheduled restart | `playbooks/win_restart_cancel.yml` | On demand (Check first = what it removes) | [WINDOWS.md](WINDOWS.md#schedule-a-restart) |
| VMware - trust store report | `playbooks/vmware_trust_report.yml` | Report | [TRUST_STORES.md](TRUST_STORES.md#vmware) |
| VMware - certificate report | `playbooks/vmware_cert_report.yml` | Report | [VMWARE.md](VMWARE.md#set-it-up-2) |
| VMware - certificate mode history | `playbooks/vmware_cert_mode_history.yml` | Report | [VMWARE.md](VMWARE.md#certificate-mode-history) |
| VMware - certificate renewal | `playbooks/vmware_cert_renew.yml` | Watch | [VMWARE.md](VMWARE.md#certificates-of-vcenter-and-the-esxi-hosts-incidents-and-csrs-weekly) |
| VMware - certificate request | `playbooks/vmware_cert_request.yml` | On demand | [VMWARE.md](VMWARE.md#request-a-certificate-now) |
| VMware - certificate install - check | `playbooks/vmware_cert_install_check.yml` | Workflow step | [VMWARE.md](VMWARE.md#set-it-up-3), workflow 39: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#39-vcenter-and-esxi-certificate-install-with-an-approval) |
| VMware - certificate install - approved | `playbooks/vmware_cert_install_approved.yml` | After an approval | [VMWARE.md](VMWARE.md#the-approved-install-after-the-approval) |
| VMware - ESXi CSR over SSH | `playbooks/vmware_esxi_ssh_csr.yml` | On demand | [VMWARE.md](VMWARE.md#esxi-certificates-over-ssh-the-csr-on-the-host-the-install-after-an-approval) |
| VMware - ESXi certificate install over SSH - check | `playbooks/vmware_esxi_ssh_install_check.yml` | Workflow step | [VMWARE.md](VMWARE.md#esxi-certificates-over-ssh-the-csr-on-the-host-the-install-after-an-approval), workflow 53: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#53-esxi-certificate-install-over-ssh-with-an-approval) |
| VMware - ESXi certificate install over SSH - approved | `playbooks/vmware_esxi_ssh_install_approved.yml` | After an approval | [VMWARE.md](VMWARE.md#esxi-certificates-over-ssh-the-csr-on-the-host-the-install-after-an-approval) |
| VMware - version report | `playbooks/vmware_version_report.yml` | Report | [VMWARE.md](VMWARE.md#the-vmware-version-report) |
| VMware - hardware inventory | `playbooks/vmware_hardware_report.yml` | Report | [VMWARE.md](VMWARE.md#the-vmware-hardware-inventory) |
| VMware - VM placement snapshot | `playbooks/vmware_placement_snapshot.yml` | Watch (every 60 minutes) | [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md#the-vms-of-a-past-outage) |
| Network device certificate report | `playbooks/net_cert_report.yml` | Report | [NETWORK_CERTS.md](NETWORK_CERTS.md#templates) |
| Network device certificate renewal | `playbooks/net_cert_renew.yml` | Watch | [NETWORK_CERTS.md](NETWORK_CERTS.md#the-renewal) |
| PKI - DoD bundle check | `playbooks/pki_bundle_check.yml` | Watch | [CERT_INSTALL.md](CERT_INSTALL.md#keeping-the-ca-bundle-current) |

The certificate inventory for a dashboard (CSV, JSON, SQL Server) is a setting of the certificate
reports, not a template of its own: [CERT_INVENTORY.md](CERT_INVENTORY.md).

## VMware (vCenter)

Every VMware template: no Limit, the **VMware vCenter** credential, an execution environment with the
VMware collection ([VMWARE.md](VMWARE.md#before-you-start)).

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| VM - restart | `playbooks/vm_reboot.yml` | On demand | [VMWARE.md](VMWARE.md#the-templates) (each template's survey) |
| VM - shut down | `playbooks/vm_shutdown.yml` | On demand | [VMWARE.md](VMWARE.md#the-templates) |
| VM - snapshot | `playbooks/vm_snapshot.yml` | On demand | [VMWARE.md](VMWARE.md#the-templates) |
| VM - delete snapshot | `playbooks/vm_snapshot_delete.yml` | On demand | [VMWARE.md](VMWARE.md#the-templates) |
| VM - notes | `playbooks/vm_notes.yml` | On demand | [VMWARE.md](VMWARE.md#the-templates) |
| VM - change VLAN | `playbooks/vm_vlan.yml` | On demand | [VMWARE.md](VMWARE.md#the-templates) |
| VM - secure boot report | `playbooks/vm_secure_boot_report.yml` | Report | [VMWARE.md](VMWARE.md#the-templates) |
| VM - datastore report | `playbooks/vm_datastore_report.yml` | Report | [VMWARE.md](VMWARE.md#the-templates) |
| VM - inventory report | `playbooks/vm_inventory_report.yml` | Report | [VMWARE.md](VMWARE.md#the-vm-inventory-report) |
| VM - VMware Tools inventory | `playbooks/vm_tools_report.yml` | Report | [VMWARE.md](VMWARE.md#the-vmware-tools-inventory) |
| VM - import Aria history | `playbooks/vm_aria_import.yml` | Check only or Import (06:00 Europe/Berlin after validation) | [VMWARE.md](VMWARE.md#vm-history-from-aria-operations) |
| VM - collect performance | `playbooks/vm_metrics_collect.yml` | Watch (04:00 and 16:00 Europe/Berlin) | [VMWARE.md](VMWARE.md#vm-performance-history) |
| VM - right-sizing report | `playbooks/vm_rightsizing_report.yml` | Report | [VMWARE.md](VMWARE.md#the-vm-right-sizing-report) |
| VM - snapshot report | `playbooks/vm_snapshot_report.yml` | Workflow step | [VMWARE.md](VMWARE.md#set-it-up-once), workflow 19: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#19-snapshot-cleanup-with-approval) |
| VM - snapshot cleanup | `playbooks/vm_snapshot_cleanup.yml` | After an approval | [VMWARE.md](VMWARE.md#snapshots-the-report-the-cleanup-and-the-approval-workflow) |
| VM - refresh the pick lists | `playbooks/vm_pick_refresh.yml` | Watch | [VMWARE.md](VMWARE.md#set-it-up-once-1) |
| VM - delete picked snapshots | `playbooks/vm_snapshot_delete_picked.yml` | Workflow step | [VMWARE.md](VMWARE.md#pick-lists-choose-what-to-restart-which-snapshots-to-delete), workflow 26: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#26-delete-picked-snapshots-with-approval-on-demand) |
| VM - resize - check | `playbooks/vm_resize_check.yml` | Workflow step | [VM_RESIZE.md](VM_RESIZE.md), workflow 55 |
| VM - resize - apply | `playbooks/vm_resize_apply.yml` | Workflow step | [VM_RESIZE.md](VM_RESIZE.md), workflow 55 only after approval |
| VM - restart picked VMs | `playbooks/vm_reboot_picked.yml` | Workflow step | [VMWARE.md](VMWARE.md#pick-lists-choose-what-to-restart-which-snapshots-to-delete), workflow 27: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#27-restart-picked-or-hung-vms-with-approval-on-demand) |
| VM - health report | `playbooks/vm_health_report.yml` | Report | [VMWARE.md](VMWARE.md#set-up-the-report), workflow 18: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#18-vmware-daily-checks-health-alarms-then-acts-analysis-daily) |
| VM - alarms report | `playbooks/vm_alarm_report.yml` | Report | [VMWARE.md](VMWARE.md#set-up-the-report-1) |
| VM - alarms ACT analysis | `playbooks/vm_alarm_act_analysis.yml` | Report | [VMWARE.md](VMWARE.md#the-act-analysis) |
| VM - ask a question | `playbooks/vm_ask.yml` | On demand | [VM_ASK.md](VM_ASK.md#set-it-up-in-aap) |
| VMware ask - deploy | `playbooks/vmware_ask_deploy.yml` | Setup or test | [VMWARE_ASK.md](VMWARE_ASK.md#set-it-up) |
| Site portal - sources | `playbooks/site_portal_sources.yml` | From VI & NetApp, Sources. Uses the setup account to start the source login job | [SITE_PORTAL.md](SITE_PORTAL.md) |
| Site portal - source login | `playbooks/site_portal_source_login.yml` | Only from Site portal - sources. Prompt for Variables and Credentials | [SITE_PORTAL.md](SITE_PORTAL.md) |
| Site portal - refresh LDAP login | `playbooks/site_portal_refresh_ldap.yml` | After CyberArk rotation or daily | [SITE_PORTAL.md](SITE_PORTAL.md#troubleshooting) |
| Site portal - refresh ACT key | `playbooks/site_portal_refresh_act_key.yml` | When the ACT model key expires | [PORTAL_ASK_ACT.md](PORTAL_ASK_ACT.md#when-the-key-expires) |
| Site portal - deploy | `playbooks/site_portal_deploy.yml` | Setup or test; keeps the AAP credential it has (`keep_attached: aap`) | [SITE_PORTAL.md](SITE_PORTAL.md#set-it-up) |
| Site portal - check | `playbooks/site_portal_check.yml` | Setup or test (read-only); keeps the AAP credential it has (`keep_attached: aap`) | [SITE_PORTAL.md](SITE_PORTAL.md#site-portal---check) |
| VM - outage watch | `playbooks/vm_outage_watch.yml` | Watch | [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md#set-it-up); the outage review, launched by hand with `vm_watch_review: true`: [the guide](VM_OUTAGE_WATCH.md#review-an-outage-the-time-line); workflow 28: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#28-vm-outage-watch-every-5-to-15-minutes) |
| VM - vCenter log analysis | `playbooks/vm_log_analysis.yml` | On demand | [LOG_ANALYSIS.md](LOG_ANALYSIS.md#set-it-up-in-aap) |
| VM - capacity planning | `playbooks/vm_capacity_report.yml` | Report | [VMWARE.md](VMWARE.md#set-it-up) |
| VM - VMs created report | `playbooks/vm_created_report.yml` | Report | [VMWARE.md](VMWARE.md#set-up-the-report-every-friday-at-noon) |
| ESXi - security settings | `playbooks/esxi_security.yml` | Watch | [VMWARE.md](VMWARE.md#set-it-up-1) |
| ESXi - network check | `playbooks/esxi_network_check.yml` | Report | [VMWARE.md](VMWARE.md#the-esxi-network-check-vmkping-vmotion-mtu-storage-latency) |
| VM - deploy settings finder | `playbooks/vm_deploy_inventory.yml` | Setup or test | [VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md#5-find-the-names-the-deploy-settings-finder) |
| VM - deploy from change (no touch) | One workflow node | Builds a clean change or sends it to approval | [VM deploy guide](VM_DEPLOY_GUIDE.md#no-touch-a-clean-change-builds-without-an-approval) |
| VM - deploy placement change | `playbooks/vm_deploy_placement.yml` | Portal approvers | [VM deploy guide, step 8](VM_DEPLOY_GUIDE.md#changing-the-placement-before-the-approval) |
| VM - deploy from ServiceNow ticket | `playbooks/vm_deploy_from_ticket.yml` | Workflow step | [VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md#6-the-deploy-job-template), the approval workflow: [step 8](VM_DEPLOY_GUIDE.md#8-the-approval-workflow-propose-approve-build) |
| VM - pick up deploy tickets | `playbooks/vm_deploy_poll.yml` | Watch | [VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md#9-the-scheduled-pickup) |

## Horizon 8 (VDI)

Every Horizon template: any inventory (the jobs run on the AAP side), the **Horizon API** credential,
read only or acting ([HORIZON.md](HORIZON.md#step-3-the-job-templates)).

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Horizon - API test | `playbooks/horizon_api_test.yml` | Setup or test | [HORIZON.md](HORIZON.md#step-3-the-job-templates) |
| Horizon - health report | `playbooks/horizon_health_report.yml` | Report | [HORIZON.md](HORIZON.md#reports-and-schedules) |
| Horizon - capacity report | `playbooks/horizon_capacity_report.yml` | Report | [HORIZON.md](HORIZON.md#reports-and-schedules) |
| Horizon - events report | `playbooks/horizon_events_report.yml` | Report | [HORIZON.md](HORIZON.md#events-report) |
| Horizon - settings report | `playbooks/horizon_settings_report.yml` | Report | [HORIZON.md](HORIZON.md#settings-report) |
| Horizon - sessions report | `playbooks/horizon_sessions_report.yml` | Report | [HORIZON.md](HORIZON.md#sessions-report) |
| Horizon - logon times report | `playbooks/horizon_logon_report.yml` | Report | [HORIZON.md](HORIZON.md#logon-times-report) |
| Horizon - FSLogix profiles report | `playbooks/horizon_fslogix_report.yml` | Report | [HORIZON.md](HORIZON.md#fslogix-profiles-report) |
| Horizon - internal VMs report | `playbooks/horizon_internal_vms_report.yml` | Report | [HORIZON.md](HORIZON.md#internal-vms-report) |
| Horizon - message users | `playbooks/horizon_message_users.yml` | On demand | [HORIZON.md](HORIZON.md#message-users) |
| Horizon - host maintenance plan | `playbooks/horizon_host_maintenance_plan.yml` | Workflow step | [HORIZON.md](HORIZON.md#workflow-esxi-host-maintenance) |
| Horizon - host maintenance start | `playbooks/horizon_host_maintenance_start.yml` | After an approval | [HORIZON.md](HORIZON.md#workflow-esxi-host-maintenance) |
| Horizon - host maintenance end | `playbooks/horizon_host_maintenance_end.yml` | On demand | [HORIZON.md](HORIZON.md#workflow-esxi-host-maintenance) |
| Horizon - desktops check | `playbooks/horizon_desktops_check.yml` (`horizon_desktops_mode: approval`; workflow 30's first step) | Workflow step | [HORIZON.md](HORIZON.md#workflow-fix-broken-desktops-with-an-approval) |
| Horizon - fix the approved desktops | `playbooks/horizon_desktops_fix_approved.yml` | After an approval | [HORIZON.md](HORIZON.md#workflow-fix-broken-desktops-with-an-approval) |
| Horizon - golden image check | `playbooks/horizon_image_check.yml` | Report | [HORIZON.md](HORIZON.md#golden-image-check) |
| Horizon - image push plan | `playbooks/horizon_image_push_plan.yml` | Workflow step | [HORIZON.md](HORIZON.md#workflow-push-a-new-golden-image-with-an-approval) |
| Horizon - push the approved image | `playbooks/horizon_image_push_approved.yml` | After an approval | [HORIZON.md](HORIZON.md#workflow-push-a-new-golden-image-with-an-approval) |
| Horizon - user help | `playbooks/horizon_user_help.yml` | On demand | [HORIZON.md](HORIZON.md#user-help-the-service-desk) |
| Horizon - session cleanup | `playbooks/horizon_session_cleanup.yml` | Watch | [HORIZON.md](HORIZON.md#session-cleanup) |

## Network devices, mail relays and storage

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Network config backup | `playbooks/net_config_backup.yml` | Watch | [NETWORK_CONFIG.md](NETWORK_CONFIG.md#templates) |
| Network config load | `playbooks/net_config_load.yml` | Workflow step | [NETWORK_CONFIG.md](NETWORK_CONFIG.md#a-load-with-an-approval) |
| Network config load (dry run) | `playbooks/net_config_load.yml` (`site_dry_run_only: true`: refused unless Check) | Workflow step: always Check, before the load workflow's approval | [NETWORK_CONFIG.md](NETWORK_CONFIG.md#a-load-with-an-approval) |
| Mail relay - whitelist plan | `playbooks/mail_relay_plan.yml` | Workflow step | [MAIL_RELAY.md](MAIL_RELAY.md#set-it-up-once), workflow 38: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#38-add-or-remove-an-smtp-relay-whitelist-address-with-an-approval) |
| Mail relay - apply the approved whitelist change | `playbooks/mail_relay_approved.yml` | After an approval | [MAIL_RELAY.md](MAIL_RELAY.md#set-it-up-once) |
| Mail relay - unused addresses plan | `playbooks/mail_relay_unused.yml` | Workflow step | [MAIL_RELAY.md](MAIL_RELAY.md#remove-the-addresses-that-sent-no-mail), workflow 38: [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#38-add-or-remove-an-smtp-relay-whitelist-address-with-an-approval) |
| Mail relay - format the whitelist | `playbooks/mail_relay_format.yml` | On demand (Check first) | [MAIL_RELAY.md](MAIL_RELAY.md#format-the-list-one-address-per-line) |
| NetApp ONTAP health report | `playbooks/ontap_health_report.yml` | Report | [NETAPP.md](NETAPP.md#set-it-up) |
| NetApp ONTAP hardware inventory | `playbooks/ontap_hardware_report.yml` | Report | [NETAPP.md](NETAPP.md#the-hardware-inventory) |
| NetApp ONTAP - capacity trends | `playbooks/ontap_capacity_trends.yml` | Report | [NETAPP.md](NETAPP.md#capacity-trends) |
| NetApp - refresh volume list | `playbooks/ontap_volume_list.yml` | Watch (every 30 minutes) | [NETAPP.md](NETAPP.md#expand-a-volume) |
| SolarWinds - unmanage / re-manage hosts | `playbooks/solarwinds_node_manage.yml` | On demand (dry run by default) | [OPS_ACTIONS.md](OPS_ACTIONS.md) |
| SolarWinds - refresh node pick list | `playbooks/solarwinds_pick_refresh.yml` | Watch (every 30 minutes) | [OPS_ACTIONS.md](OPS_ACTIONS.md#pick-list) |
| Linux - PCP enable | `playbooks/linux_pcp_enable.yml` | On request | [CONTAINERS.md](CONTAINERS.md) |
| Podman - container inventory | `playbooks/podman_inventory.yml` | Every five minutes | [CONTAINERS.md](CONTAINERS.md) |
| Podman - container action | `playbooks/podman_container_action.yml` | On demand (start, logs, inspect) | [CONTAINERS.md](CONTAINERS.md) |
| VMware - host maintenance mode | `playbooks/vmware_host_maintenance.yml` | On demand (dry run by default) | [OPS_ACTIONS.md](OPS_ACTIONS.md) |
| NetApp - delete snapshots | `playbooks/ontap_snapshot_delete.yml` | On demand (Check previews selected snapshots) | [NETAPP_SNAPSHOTS.md](NETAPP_SNAPSHOTS.md) |
| NetApp - snapshot reclaim estimate | `playbooks/ontap_snapshot_estimate.yml` | On demand (read only) | [NETAPP_SNAPSHOTS.md](NETAPP_SNAPSHOTS.md) |
| NetApp - expand a volume | `playbooks/ontap_volume_expand.yml` | On demand (the survey's list; Check = the plan) | [NETAPP.md](NETAPP.md#expand-a-volume) |
| Cisco UCS inventory | `playbooks/ucs_inventory_report.yml` | Report | [UCS.md](UCS.md#set-it-up) |
| SolarWinds - snapshot | `playbooks/solarwinds_snapshot.yml` | Watch (every 10 minutes) | [REPORT_DATABASE.md](REPORT_DATABASE.md#the-solarwinds-snapshot-1960) |

## Tenable.sc (ACAS)

Any inventory with the hosts to scan (they come from `tenable_scan_target`, not the Limit), the **Tenable.sc API**
credential ([TENABLE.md](TENABLE.md#step-3-the-job-template)).

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Tenable.sc - scan | `playbooks/tenable_scan.yml` | On demand or scheduled; a change (scans are launched) - a report only until a policy and a repository are set | [TENABLE.md](TENABLE.md#step-3-the-job-template) |

## ServiceNow, AAP and the reports

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| ServiceNow - test ticket | `playbooks/servicenow_test_ticket.yml` | Setup or test | [SERVICENOW_SETUP.md](SERVICENOW_SETUP.md#step-7-the-servicenow---test-ticket-template) |
| ServiceNow - catalog test | `playbooks/servicenow_catalog_test.yml` | Setup or test | [CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md#step-3---the-catalog-test) |
| ServiceNow tickets | `playbooks/servicenow_tickets.yml` | Workflow step | [SETUP_AAP.md](SETUP_AAP.md#servicenow-tickets), [RUNBOOKS.md](RUNBOOKS.md#servicenow-tickets-playbooksservicenow_ticketsyml) |
| ServiceNow health | `playbooks/servicenow_health.yml` | Watch | [SETUP_AAP.md](SETUP_AAP.md#servicenow-health) |
| ServiceNow health - nodes | `playbooks/servicenow_health.yml` (`servicenow_health_part: nodes`; a self-hosted instance) | Watch | [SETUP_AAP.md](SETUP_AAP.md#servicenow-health---nodes) |
| ServiceNow - availability | `playbooks/servicenow_availability.yml` | Watch (every 5 to 15 minutes) | [AVAILABILITY.md](AVAILABILITY.md#set-it-up) |
| ServiceNow - demand publish | `playbooks/servicenow_demand_publish.yml` | On demand from the portal, one confirmed request | [PORTAL_DEMANDS.md](PORTAL_DEMANDS.md#publish-to-servicenow) |
| ServiceNow - demand sync | `playbooks/servicenow_demand_sync.yml` | Watch (every 15 minutes; read-only GET on `dmn_demand`) | [PORTAL_DEMANDS.md](PORTAL_DEMANDS.md#servicenow-sync) |
| ServiceNow - weekly activity report | `playbooks/servicenow_war.yml` | Report | [SERVICENOW_WAR.md](SERVICENOW_WAR.md#step-2-the-job-template) |
| ServiceNow - ticket insights | `playbooks/servicenow_insights.yml` | Report | [SERVICENOW_INSIGHTS.md](SERVICENOW_INSIGHTS.md#step-2-the-job-template) |
| ServiceNow - ticket insights (about to breach) | `playbooks/servicenow_insights.yml` with `servicenow_insights_mode: breach` | Report | [SERVICENOW_INSIGHTS.md](SERVICENOW_INSIGHTS.md#hourly-refresh) |
| ServiceNow clone - set up access | `playbooks/servicenow_clone_setup_access.yml` | Setup or repair (Check first; idempotent) | [SERVICENOW_CLONE_ACCESS.md](SERVICENOW_CLONE_ACCESS.md) |
| ServiceNow clone - check access | `playbooks/servicenow_clone_check_access.yml` | Workflow step 0 or standalone (read-only) | [SERVICENOW_CLONE_ACCESS.md](SERVICENOW_CLONE_ACCESS.md) |
| ServiceNow clone - 01 preflight | `playbooks/servicenow_clone_preflight.yml` | Workflow step (Check = dry run; read-only) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 02 PROD dump | `playbooks/servicenow_clone_prod_dump.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - snapshot DEV | `playbooks/servicenow_clone_snapshot_dev.yml` | Workflow step, twice: pre and post (Check = dry run; VMware vCenter + Machine) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 04 stop DEV | `playbooks/servicenow_clone_stop_dev.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 05 DEV export | `playbooks/servicenow_clone_dev_export.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 07 drop and create DEV | `playbooks/servicenow_clone_drop_create.yml` | Workflow step (Check first; destructive after approval) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 08 restore PROD | `playbooks/servicenow_clone_restore_prod.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 10 reimport DEV tables | `playbooks/servicenow_clone_reimport_dev.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 11 apply property updates | `playbooks/servicenow_clone_apply_props.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 12 runtime resets and mail off | `playbooks/servicenow_clone_resets.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 13 SSO redirect | `playbooks/servicenow_clone_sso.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 14 SAML URLs | `playbooks/servicenow_clone_saml.yml` | Workflow step (Check first; serialized) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| ServiceNow clone - 15 start DEV and verify | `playbooks/servicenow_clone_start_dev.yml` | Workflow step (Check first; after start approval) | [SERVICENOW_CLONE.md](SERVICENOW_CLONE.md) |
| AAP - report email question | `playbooks/aap_email_question.yml` | Setup or test | [EMAIL_REPORTS.md](EMAIL_REPORTS.md#also-email-the-report-to-asked-at-launch) |
| AAP - set up Event-Driven Ansible | `playbooks/aap_eda_setup.yml` | Setup or test | [SETUP_AAP.md](SETUP_AAP.md#aap---set-up-event-driven-ansible) |
| AAP - set execution environment | `playbooks/aap_ee.yml` | Setup or test | [SETUP_AAP.md](SETUP_AAP.md#aap---set-execution-environment), [EXECUTION_ENVIRONMENT.md](EXECUTION_ENVIRONMENT.md#step-3-use-it) |
| AAP jobs - leave hosts out (site_exclude_hosts) | `playbooks/site_exclude.yml` | Not a job template: the first play every playbook on hosts imports (README, "Leave hosts out of every job") | [VARIABLES_REFERENCE.md](VARIABLES_REFERENCE.md#site_exclude) |
| Workflow dry run - the guard (1.107.0) | `playbooks/workflow_dry_run.yml` | Not a job template. The imported guard ensures a dry-run template runs as Check only and refuses Run. Every step after an approval must use a Run template. *AAP - set up job templates* checks this when it builds or checks the workflow. | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#the-job-makes-them-11070) |
| AAP - add workflow gates | `playbooks/aap_workflow_gates.yml` | Setup (Check first): the gate into your own workflows | [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#the-gate-the-approval-only-when-the-check-has-a-plan-1670), step 103 |
| AAP - set up portal actions | `playbooks/aap_portal_setup.yml` | Setup or test (Check first) | [SITE_PORTAL.md](SITE_PORTAL.md#setting-it-up-in-aap), step 102 |
| AAP - set up job templates | `playbooks/aap_templates_setup.yml` | Setup (Check first): make the job templates from aap/job_templates.yml | [SETUP_AAP.md](SETUP_AAP.md#create-the-job-templates-from-the-catalog) |
| AAP - describe templates | `playbooks/aap_templates_setup.yml` (`aap_templates_describe: true`, `aap_templates_describe_only: true`) | Setup (Check first): only the descriptions - Does, Targets, Produces, Supports, Contact - on every template and workflow it knows; nothing made or changed besides | [SETUP_AAP.md](SETUP_AAP.md#describe-the-templates) |
| AAP - move templates to another inventory | `playbooks/aap_inventory_move.yml` | Setup (Check first): job templates, workflows, nodes and schedules from one inventory to another | [SETUP_AAP.md](SETUP_AAP.md#move-templates-to-another-inventory) |
| AAP - set up credentials | `playbooks/aap_credentials_setup.yml` | Setup (Check first): rename credentials, attach them to job templates | [SETUP_AAP.md](SETUP_AAP.md#rename-and-attach-credentials) |
| AAP - health check | `playbooks/aap_health_check.yml` | Report | [AAP_HEALTH_CHECK.md](AAP_HEALTH_CHECK.md#set-it-up-in-aap) |
| AAP - backup | `playbooks/aap_backup.yml` | On demand or weekly (Check first); serialized | [AAP_BACKUP.md](AAP_BACKUP.md#step-3-run-aap---backup) |
| AAP - list backup targets | `playbooks/aap_backup_targets.yml` | Setup or test (read-only; never picks) | [AAP_BACKUP.md](AAP_BACKUP.md#step-1-list-backup-targets) |
| AAP - bundle for air-gap | `playbooks/aap_backup_bundle.yml` | On demand (Check first); serialized | [AAP_BACKUP.md](AAP_BACKUP.md#step-4-assemble-the-air-gap-bundle) |
| AAP - host-side backup timer (shell-only, not a job template) | `playbooks/aap_backup_timer.yml` | Not a job template: shell only on the AAP host as `ansible`; installs or removes the optional timer | [AAP_BACKUP.md](AAP_BACKUP.md#step-5-optional-retention-and-host-side-backup-timer) |
| Site - readiness check | `playbooks/site_readiness_check.yml` | Setup or test (read-only) | [AIRGAP_READINESS.md](AIRGAP_READINESS.md#site---readiness-check) |
| AAP - template variables audit | `playbooks/aap_template_audit.yml` | Report | [TEMPLATE_AUDIT.md](TEMPLATE_AUDIT.md#set-it-up-in-aap) |
| Report website - copy | `playbooks/report_web_copy.yml` | Watch | [WEB_REPORTS.md](WEB_REPORTS.md#the-copy-job-report-templates-in-any-execution-environment) |

## Outage documents (AAR and SOP)

| Job template | Playbook | Kind | How-to |
|---|---|---|---|
| Outage AAR - Word document | `playbooks/incident_aar.yml` | On demand (a survey) | [INCIDENT_DOCS.md](INCIDENT_DOCS.md#set-it-up) |
| SOP - Word document | `playbooks/incident_sop.yml` | On demand (a survey) | [INCIDENT_DOCS.md](INCIDENT_DOCS.md#set-it-up) |
| AAP - incident document surveys | `playbooks/incident_docs_survey.yml` | Setup or test | [INCIDENT_DOCS.md](INCIDENT_DOCS.md#set-it-up) |

## What one job hands to the next

In a workflow, a job hands its results to the steps after it as **job artifacts** (`set_stats`; on a
finished job: **Details** > **Artifacts**). Only these hand-overs exist. Without its hand-over, a job
after an approval stops and says why - nothing is changed. The exceptions work on their own too: the
snapshot cleanup finds its own candidates, and a pick-list template's first run is its plan
([VMWARE.md](VMWARE.md#snapshots-the-report-the-cleanup-and-the-approval-workflow)).

| From | Hands over | To | Workflow |
|---|---|---|---|
| Health check, Windows health check, Troubleshoot, Windows troubleshoot, Database health, Certificate report, Windows certificate report, Trust store report, Windows - trust store report, POA&M status, VM - outage watch, STIG drift report, Network performance report | `site_health`, `site_health_targets` (the findings, per host) | ServiceNow tickets | 1, 2, 6, 7, 8, 12, 13, 17, 28, 33, 34 |
| Health check or Troubleshoot with ACT (`use_act`, `site_act_level: diagnose`) | `act_triage` (ACT's proposed fix), `site_health` | Apply approved ACT fix | 5 |
| Service watch - check | `service_watch_fix` | Service watch - apply approved fix | [SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md#part-6-the-workflow), Part 6 |
| fapolicyd - check | `fapolicyd_workflow_plan` | fapolicyd - approved | 36 |
| Certificate install - check, Windows certificate install - check | `cert_install_plan` | Certificate install - approved, Windows certificate install - approved | 29 |
| Linux - disk space report | `disk_cleanup_plan`, `disk_cleanup_plan_workflow` (only for the cleanup in the same workflow) | Linux - tmp cleanup | 42 |
| Linux - auditd tuning - check | `auditd_tuning_workflow_plan` | Linux - auditd tuning | [52. Auditd tuning, with an approval](WORKFLOWS_AND_SCHEDULES.md#52-auditd-tuning-with-an-approval) |
| VM - snapshot report | `vm_snapshot_cleanup_candidates` (only for the cleanup in the same workflow) | VM - snapshot cleanup | 19 |
| VM - delete picked snapshots (its plan run) | `vm_snapshot_pick_plan` | the same template, after the approval | 26 |
| VM - restart picked VMs (its plan run) | `vm_reboot_pick_plan` | the same template, after the approval | 27 |
| Horizon - desktops check (`horizon_desktops_mode: approval`) | `horizon_desktops_fix` | Horizon - fix the approved desktops | 30 |
| Horizon - image push plan | `horizon_push_plan` | Horizon - push the approved image | 31 |
| VM - deploy from ServiceNow ticket (proposal) | not an artifact: the ticket's `[AAP] Checked` work note | the same template, after the approval | [VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md#8-the-approval-workflow-propose-approve-build), step 8 |
| every report job, with `report_web_copy: true` | `site_report_page` (the page, packed) | Report website - copy, read through AAP's API - no workflow | [WEB_REPORTS.md](WEB_REPORTS.md#the-copy-job-report-templates-in-any-execution-environment) |

The other reports keep their results as artifacts too (`vm_health`, `ad_health`, `log_analysis`...),
for your own use - no step here reads them. They do **not** feed *ServiceNow tickets*: put a
notification on failure on those templates instead (the `*_fail: true` settings make them red when
they find a problem).

The numbers are the workflows in [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md), with every
link and every answer.
