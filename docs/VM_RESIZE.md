# Resize VMs with approval

In **VI & NetApp → Right-sizing**, select up to ten VMs, adjust the suggested sizes
and give a reason. Workflow 55 shows each VM's old and new sizes, warnings and
downtime. Read the refused rows too. Approval expires after 24 hours. Changes
start immediately after approval, one VM at a time.

| Mode | What happens |
|---|---|
| Live | Supported growth uses hot-add. A failure never triggers shutdown. |
| Shutdown | A decrease or growth without hot-add uses VMware Tools to shut down the guest. The job starts it again and checks Tools. |
| Offline | A VM already off stays off. |

The check job verifies the recommendation, age, direction and minimum sizes,
including the Windows settings. Guest minimums apply only to resources that change.
A newer report can replace the row during approval.
The apply job uses the approved sizes without reading the report database.

Before each change, the job verifies the approval, protected list, partner groups,
permissions and placement. It compares both instance UUIDs, the VM inventory ID,
size, socket layout, hot-add switches, mode, power, reservations and limits with
the plan. If these facts differ, the job skips the untouched VM.

After guest shutdown, the job checks only identity, power, old size and socket
layout. The plan's `change_version` is informational. Each write uses the current
vCenter configuration version. If a start task ends in error, the job checks that the same VM
is off at the requested size with the expected layout and no active task.
It tries to restore the old size once and resumes trying to start the VM.
A lost reply alone never triggers a restore.
A running VM stays on even if Tools never answers.
**Put the old size back** requires the original apply job's saved result from the same
organization and project, the same VM inventory ID and a new approval. A restore cannot itself be restored.

## Using the portal

1. Open **VI & NetApp → Right-sizing**, tick up to 10 VMs and click **Request resize ›**. The button appears only when `vm_resize` is set up, the report database is present, and you have Run access on **VM - resize (approved)**. Results older than 36 hours or more than 10 usable VMs disable the button with the reason. A ticked row that cannot be requested shows why at the tick.
2. On the request page (`/portal/ops/resize`), adjust sizes with the native pick lists (whole vCPUs; memory changes in whole GB; recommended direction only, within half to double, respecting guest minimums). Check each VM's mode chip (**Live**, **Needs a shutdown**, **Off now**, or **Checked by the job**), notes, and the folded **Not in this request** list. Click **Leave off** to drop a VM, enter a plain 5–200 character reason, and click **Check and request approval**. Changes start right after approval (24-hour approval limit).
3. On the job page, review the check plan, warnings, and refused VMs. While the apply job runs, finished VMs appear one line at a time from `SA-RESIZE-RESULT` log lines. At the end, read the result table (outcome, code, one-line fix) and, for changed VMs, click **Put the old size back ›** (swapped, locked sizes, own reason, own approval). A cancelled job has no saved result and offers no restore; a restore result offers no further restore.
4. Opening **Actions → Resize VMs (approved)** never shows a raw JSON field; it links back to **VI & NetApp › Right-sizing**.

## Set up

1. Map `vmware` and `aap` for both jobs in `aap_templates_credentials`.
   Only the check job needs `report_db_reader` with SELECT on `vm_rightsize_result`.
   Add your report database reader credential there; without it the check job and the workflow are not built.
   The AAP account needs read access to workflow jobs, their templates, nodes,
   approvals, both child jobs and artifacts. Use the existing all-in-one EE.
2. Give the VMware account inventory read access, including VM configuration, guests,
   tasks, hosts, resource pools and compatibility checks. Grant **Virtual machine →
   Configuration → Change CPU count** and **Change Memory** for the selected resources.
   Guest shutdown and restart also need **Interaction → Power off** and **Power on**.
   Shutdown uses the guest API only.
3. Run **AAP - set up job templates**. The job reads the workflow name from AAP.
   The default for `vm_resize_workflow_name` is **VM - resize (approved)**.
   Keep both jobs and the workflow in the same organization.
   Grant launch rights on the workflow only. Keep Variables prompts off and concurrent
   apply jobs disabled. The two survey fields are `vm_resize_request` and `portal_requested_by`.
   The check job reads both answers from AAP as plain text and never runs them as a template.
4. List AAP, vCenter and other management VMs in `vmware_protected_vms`.
   Set `vm_resize_partner_groups` to lists of partner names or VM instance UUIDs,
   for example `[[app01, app02]]`. Check unknown partners before approving.
   Run **VM - right-sizing report** with database saving enabled and full scope.
5. Run **Site portal - deploy**. The button **Request resize ›** appears after that, but it stays
   disabled with **Not enabled** until you set `portal_vm_resize_enabled: true` (default `false`).
   With it off, the portal refuses resize requests with `RESIZE-OFF` and the button shows the reason.
   Turn it on only after steps 1 to 4 are done.

## Shutdown and recovery

The job waits 900 seconds for guest shutdown (`vm_resize_shutdown_timeout`).
After that, it watches for another 1800 seconds (`vm_resize_late_timeout`).
If the guest stops late, the job starts it without resizing it.
**If the guest is still on, it may switch off later. You must then start it by hand.**
Once the job requests shutdown, any outcome other than a successful resize stops
the run. Check the failed VM or the VM marked `put_back` before continuing.

During recovery the job retries failed reads and logins at 10-second intervals.
Each vCenter request has a 60-second socket timeout. After a lost write reply,
the job waits for two idle task lists at least five seconds apart, then checks
size and power before another write. It never repeats the size change.
The normal task window is 300 seconds (`vm_resize_task_timeout`) plus 120 seconds
(`vm_resize_task_late_timeout`). Once the VM stops, the job has up to
`vm_resize_late_timeout` seconds to recover. If recovery times out, check active
tasks and power in vCenter. **The VM may be off and must be started by hand.**

## Troubleshooting

While the job runs, look for `SA-RESIZE-RESULT ` followed by one VM's JSON result
in the job log. AAP saves `vm_resize_result` only at play end. A canceled or
killed job has no saved result and cannot be used for **Put the old size back**.
Skips alone stay green.
After a canceled job, lost connection or unresolved task, check the last named VM in
vCenter before retrying. Wait for active tasks to finish, verify the size and start
the guest if this job shut it down. Check its console and Tools. A destroyed execution
environment cannot run recovery. Keep job history for restores.

| Code | Cause and fix |
|---|---|
| SA-RESIZE-01 | Invalid request, reason or wait limit. Use a fresh selection, a plain 5–200 character reason and positive timeouts. |
| SA-RESIZE-02 | Empty or oversized batch. Select 1–10 VMs within `vm_resize_max`. |
| SA-RESIZE-03 | Missing result, previous restore or VM mismatch. Check the original apply job, inventory ID and current size. |
| SA-RESIZE-04 | Missing, replaced, future or older than 36 hours. Check clocks and rerun the full report. |
| SA-RESIZE-05 | Ineligible lane or held result. Review history, guest and limits. |
| SA-RESIZE-06 | Current size differs from the report. Refresh Right-sizing. |
| SA-RESIZE-07 | The size is invalid, unchanged or too small. Check guest minimums and use whole GB for memory changes. |
| SA-RESIZE-08 | Held, reversed or excessive change. Follow the suggestion direction within half to double the current size. |
| SA-RESIZE-09 | Protected VM or appliance. Leave it out. |
| SA-RESIZE-10 | Partner conflict or invalid groups. Correct membership and submit one partner at a time. |
| SA-RESIZE-11 | Template, unavailable VM, active task or question. Resolve it in vCenter. |
| SA-RESIZE-12 | Fault tolerance configured. Review manually. |
| SA-RESIZE-13 | Fixed socket layout incompatible. Choose a multiple of cores per socket. |
| SA-RESIZE-14 | CPU reservation or finite MHz limit. Check by hand. |
| SA-RESIZE-15 | Memory reservation, lock or limit conflicts. Check resource settings. |
| SA-RESIZE-16 | Review manual NUMA settings. The job ignores automatic `numa.autosize.*` keys. |
| SA-RESIZE-17 | Check the workflow name, organization and job ID. Launch workflow 55. |
| SA-RESIZE-18 | Missing AAP evidence. Check API access, CA trust and job retention. |
| SA-RESIZE-19 | Approval denied, absent or expired. Resolve the concern and request again. |
| SA-RESIZE-20 | Altered plan, request or sequence. Remove extra variables from the workflow and both job templates and start a fresh workflow. |
| SA-RESIZE-21 | Missing vCenter, UUID or placement answer. Check the credential, endpoints and tasks. |
| SA-RESIZE-22 | Report read failed. Verify the table and reader grants. |
| SA-RESIZE-23 | Missing, changed or duplicate identity. Verify both UUIDs and the VM inventory ID. |
| SA-RESIZE-24 | Placement, guest limits or compatibility failed. Check host capacity, maintenance and tasks. |
| SA-RESIZE-25 | Missing VMware privileges. Check the role on this VM. |
| SA-RESIZE-26 | Live settings, power or mode drifted. Review the VM and request a new plan. |
| SA-RESIZE-27 | API or session error. Check vCenter login, tasks, size and power. |
| SA-RESIZE-28 | Interrupted job. Verify recovery before retrying. |
| SA-RESIZE-29 | Task unresolved. Wait for completion before any further action. |
| SA-RESIZE-30 | Task failed. Inspect its ID and fault in vCenter. |
| SA-RESIZE-31 | Tools unavailable. Start Tools before retrying. |
| SA-RESIZE-32 | Guest rejected shutdown. Check Tools and guest logs. |
| SA-RESIZE-33 | Shutdown timed out. Check power. If the guest switches off later, start it by hand. |
| SA-RESIZE-34 | Unexpected power or size. Compare the console and job result. |
| SA-RESIZE-35 | Startup timed out. Check admission and power. |
| SA-RESIZE-36 | Old size recovery attempted. Verify final size, power and capacity. |
| SA-RESIZE-37 | The VM is on at the reported size, but Tools did not answer. The run stops. Check the console and Tools service. |
| SA-RESIZE-38 | Earlier VM stopped this batch. Resolve it and resubmit untouched VMs. |
| SA-RESIZE-39 | All refused. Correct the listed causes before requesting again. |
| RESIZE-OFF | VM resize is off on this portal (`portal_vm_resize_enabled` is false). Ask the portal admin to set it to true after the set-up steps. |
| SA-RESIZE-40 | Direct or generic launch blocked. Start VM resizes from VI & NetApp › Right-sizing. |
| SA-RESIZE-41 | Missing Run permission on VM - resize (approved). Ask a portal admin to grant Run access. |
| SA-RESIZE-42 | Action vm_resize, workflow, or report database unavailable. Check portal setup and the Report database credential. |
| SA-RESIZE-43 | Invalid request format, key, duplicate JSON key, or value type. Reload Right-sizing and submit a fresh selection. |
| SA-RESIZE-44 | Reason must be 5–200 plain characters with no control characters or template braces. |
| SA-RESIZE-45 | Empty selection or over the VM cap (1–10 VMs per request; at most 50 IDs per query). |
| SA-RESIZE-46 | Duplicate VM in request. Remove the repeated entry and try again. |
| SA-RESIZE-47 | Unknown VM or missing valid vCenter/VM/run UUID. Refresh Right-sizing and rerun the full report. |
| SA-RESIZE-48 | VM is hidden or ignored on VI & NetApp. Bring it back in Hidden and ignored before requesting a resize. |
| SA-RESIZE-49 | VM is protected, excluded, or a management appliance. Leave it out of the request. |
| SA-RESIZE-50 | Ineligible lane or flags. Only Give back and Add rows without CPU limits or memory taken back are allowed. |
| SA-RESIZE-51 | Right-sizing result is older than 36 hours or in the future. Run the full VM - right-sizing report first. |
| SA-RESIZE-52 | VM's vCenter is not in the portal's allowed vCenters. Check vCenter configuration. |
| SA-RESIZE-53 | Cluster partner conflict. Leave one partner off and request it in a separate run. |
| SA-RESIZE-54 | Target size breaks Rule H (direction, half–double, guest floor, whole GB, or held resource). Pick an allowed option. |
| SA-RESIZE-55 | Restore job not found or not visible to you. Check the job ID and your access. |
| SA-RESIZE-56 | Restore job is not a completed apply step of workflow VM - resize (approved). |
| SA-RESIZE-57 | Apply job has no saved vm_resize_result (cancelled, killed, or running). Put the old size back is unavailable. |
| SA-RESIZE-58 | Restore of a restore is refused. Use the original resize apply job instead. |
| SA-RESIZE-59 | No changed VM from that apply job matches the restore request. |
