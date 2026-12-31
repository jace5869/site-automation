# Operations host actions

Run these two jobs from AAP with Limit empty. ANCC Operations is read-only in 1.150.0. Launch comes in a later release.

Each run needs a reason and hosts:
- a host list (the survey takes names separated by commas or newlines, Variables also take a YAML list),
- an exact vCenter cluster name (its ESXi hosts follow the list),
- or both. Empty and repeated names are dropped.

Dry run is the default. It reads the current state and says what would happen. To change anything, set dry run to
`false`. A Check job is always a dry run.

## SolarWinds - unmanage / re-manage hosts

Attach **SolarWinds (manage nodes)**. For a cluster, also attach **VMware vCenter**.

How a host finds its node:
- **Picked from the survey** (`sw_node_picked`): looked up directly by its `NodeID` (`N:<NodeID>`). Right before the
  write, the node is read again and its `Caption` must still equal the picked one (else `SA-SWNODE-04`). Works for
  servers and network gear alike, including two nodes with the same caption.
- **Typed or cluster host**: Caption or DNS equal to the full name, else the one node with that short name.
- Two nodes with the name, or two hosts on one node: refused (SA-SWNODE-03).
- An IP address alone never picks a node.
- Right before the write the node is read again by its ID. Its name must still match (else SA-SWNODE-04).

| Variable | Default | Use |
| --- | --- | --- |
| `sw_node_picked` | `[]` | Nodes picked from the survey list (`<Caption> \| <IP> \| N:<NodeID>`). Optional; `sw_node_hosts` stays as fallback. |
| `sw_node_hosts` | `[]` | Node names such as `esx01.example.mil`. |
| `sw_node_cluster` | empty | Include ESXi hosts in this cluster. |
| `sw_node_action` | `unmanage` | Set a window or select `remanage` to end it. |
| `sw_node_duration` | `1h` | Choose `30m`, `1h`, `2h`, `4h`, `8h`, `12h`, `24h`, `72h` or `until_remanage`. Applies to unmanage. |
| `sw_node_reason` | empty | Required. The survey accepts 200 characters. |
| `solarwinds_manage_reason_to` | `"off"` | Keep the reason in AAP. Set `"note"` for node notes or `"property"` for a node custom property. |
| `solarwinds_manage_reason_property` | empty | Node custom property name (e.g. `UnmanageReason`) when `solarwinds_manage_reason_to` is `"property"`. |
| `sw_node_dry_run` | `true` | Preview the changes. |
| `sw_node_max_hosts` | `50` | Maximum combined host count. |
| `sw_node_forever_days` | `3650` | Days to use for `until_remanage`. SWIS requires an end time. |
| `sw_node_timeout` | `30` | Seconds per call. |
| `sw_node_budget_seconds` | `300` | Overall time budget. Remaining hosts fail when it expires. |

Dry run and outcome:
- On a dry run, the first line of the job output and of the report says:
  `DRY RUN - nothing was changed. Set 'Dry run?' to false to do it.`
- When an unmanage finishes, the result shows the node, the `from-until` window in `report_time_zone`, and how to undo
  (`to undo: run with action remanage`).

### Adding the reason to the node's notes

With `solarwinds_manage_reason_to: "note"`, the unmanage job finishes all hosts first. It then tries to
add one note per window it set, only if the read-back showed the node unmanaged with the requested end.
If the read-back failed, showed another end or still showed the node managed, the row stays `done` and
the summary counts it as `not confirmed`. The job sends no note for that row.

The note includes the window end, the AAP job ID when available and the trimmed reason. Control characters
are removed. The whole note fits in 500 characters. Dry runs and Check mode show “would write the reason
as a node note” without writing one. Both actions show note counts with `"note"`.

Once SolarWinds confirms the node is managed, re-manage removes the reason notes this job wrote on that
node, up to 20 per run. If the window ends on its own, the note shows the end time and stays until the
next re-manage run for that host. Dry runs and Check mode never look up or remove notes.

The job counts a note as `written` only when SolarWinds returns HTTP 200 or 201 with a node note ID in
the returned JSON string. A refusal counts as `not written`. If the reply is missing or unclear, the state
is `unknown`. Check the node's notes in SolarWinds before adding a note yourself. The job skips remaining
confirmed windows when fewer than three seconds remain and counts them as `skipped`. It never retries a note.
A missing note leaves the host and job results unchanged.

**This has not yet been tested against a real SolarWinds server.** Run it once on one host and look at the node.
No AAP set-up job is needed. To keep the reason in AAP only, set `solarwinds_manage_reason_to: "off"`.

### Writing the reason to a node custom property

Set `solarwinds_manage_reason_to: "property"` and `solarwinds_manage_reason_property: "UnmanageReason"`
to store the reason on each node instead of in node notes.

To set it up:
1. In the SolarWinds web console (**Settings > All Settings > Manage Custom Properties**), create a **Text**
   custom property on **Nodes** (for example `UnmanageReason`, up to 500 characters).
2. Confirm the **SolarWinds (manage nodes)** account has **Allow Node Management Rights** (no separate
   note permission is required).
3. Set `solarwinds_manage_reason_to: "property"` and `solarwinds_manage_reason_property: "UnmanageReason"`
   in the template's Variables box or `group_vars/all.yml`, then test once on one host.

After all hosts finish, unmanage reads the node's `NodeID`, `Uri` and property once, then writes the
same `Unmanaged until ...: <reason>` text (capped at 500 characters) to confirmed windows only. Any
previous text in the property is overwritten because the node was managed; the old text (cleaned and
capped at 500 characters) is recorded in the row as `; replaced earlier text: "..."`. The job reads the
property back once: a match, or a shorter text of at least the `Unmanaged until ...: ` prefix, counts as
`written`; anything else counts as `unknown`.

Re-manage reads the property once for each node SolarWinds confirms is managed and clears it (`""`) only
when it starts with this job's `Unmanaged until ... by AAP job...: ` prefix. Text typed by a person is
left untouched and reported. Dry runs and Check mode show `would write the reason to UnmanageReason` or
`would clear this job's reason from UnmanageReason` without writing. Both actions print a summary line
(`Reason property UnmanageReason: ...`). A property error never fails the host and never prints a URI,
credential or HTTP body. HTTP 400 is reported as refused; other errors are reported as `unknown`.

### Pick list

**SolarWinds - refresh node pick list** (`playbooks/solarwinds_pick_refresh.yml`) is a read-only scheduled job that
reads `Orion.Nodes` (servers and network gear alike) using the **SolarWinds (read-only)** credential and writes the
choices into the `sw_node_picked` survey question using **Red Hat Ansible Automation Platform** (same mechanism as
`VM - refresh the pick lists`).

- Choice format: `<Caption> | <IP> | N:<NodeID>`.
- If the read fails or returns zero matching nodes, the existing survey list is kept unchanged.
- A survey made before 1.186.0 offers four durations (`1h`, `4h`, `8h`, `until_remanage`). The first refresh replaces
  them with the nine above and keeps the default. A duration list you changed yourself is left alone.
- In Check mode, it only reads and reports what it would change.

| Variable | Default | Use |
| --- | --- | --- |
| `sw_pick_templates` | `["SolarWinds - unmanage / re-manage hosts"]` | Templates whose `sw_node_picked` survey question is refreshed. |
| `sw_pick_question` | `sw_node_picked` | Survey variable name to update. |
| `sw_pick_where_names` | `[]` | Optional name patterns (`*` and `?`, any case) matched against `Caption` or `DNS`. Empty keeps all nodes. |
| `sw_pick_max` | `1000` | Maximum number of choices written; extra nodes are counted in the job output. |
| `sw_pick_timeout` | `30` | Seconds per SWIS query. |
| `sw_pick_aap_ca_path` | empty | CA file for AAP's HTTPS certificate. |

Unmanage:
- The window starts now. It ends after the duration, or after `sw_node_forever_days` for `until_remanage`.
- A node unmanaged now until the same end or later is left as it is (unchanged).
- A shorter window, or one that starts later, is replaced. The report gives the old window.
- An end without a time zone is read in `report_time_zone`.

Remanage ends the window, also a scheduled one. A node with no window is left as it is.

After a successful call the node is read again:
- Unmanage: the end must be ours. Unmanaged with another end: done, and the report says the end SolarWinds shows.
- Remanage: UnManaged must be false. Orion may keep the old window's dates, so they do not decide.
- Another state fails the host (SA-SWNODE-06). A failed read: done, with "the read-back failed".

The job uses Orion.Nodes Unmanage and Remanage for windows, optionally creates Orion.NodeNotes, and optionally updates Orion.Nodes CustomProperties. The reports' read-only credential is never used.

### No SolarWinds login reached the job

If the job stops with `SA-SWNODE-08`, check the attached credential's **Credential type** (not just its name).
That type's **Injector configuration** must match `aap/credential_types/solarwinds_manage.yml` (`SOLARWINDS_MANAGE_URL`, `SOLARWINDS_MANAGE_USERNAME`, `SOLARWINDS_MANAGE_PASSWORD`).
If the type matches, check that the credential or its external secret store supplies all three values.

## VMware - host maintenance mode

Attach **VMware vCenter**. The job reads the credential's vCenter and `vmware_vcenters` with the same account.

- A host is found by its name (any case), else by a short name only one host has.
- A cluster name must be exact and unique.
- Enter keeps at least one connected host out of maintenance in each cluster. Else nothing changes (SA-HOSTMM-06).
  So a whole cluster can only be exited.
- The account needs Host > Maintenance on each host that would change. The dry run checks it too. On enter, one host without it stops every host (SA-HOSTMM-09).

| Variable | Default | Use |
| --- | --- | --- |
| `vmware_host_maint_hosts` | `[]` | ESXi host names in execution order. |
| `vmware_host_maint_cluster` | empty | Include the whole cluster. Useful for exit. |
| `vmware_host_maint_action` | `enter` | Enter or `exit` maintenance mode. |
| `vmware_host_maint_reason` | empty | Required. The survey accepts 200 characters. |
| `vmware_host_maint_dry_run` | `true` | Preview the changes. |
| `vmware_host_maint_vsan_mode` | `ensureObjectAccessibility` | vSAN also accepts `evacuateAllData` and `noAction`. |
| `vmware_host_maint_timeout` | `1800` | Seconds per maintenance task. On timeout the job requests cancellation. |
| `vmware_host_maint_max_hosts` | `16` | Maximum combined host count. |

Enter:
- One host at a time, in the order given.
- A host with running VMs needs fully automated DRS, another healthy host and the memory for its VMs (SA-HOSTMM-04).
- The first failure stops the rest. A name vCenter does not know stops all of them, before any host enters.
- A dry run checks each host against the cluster as it is now. Earlier hosts have not moved yet.

Exit runs only on a host that vCenter shows as connected, powered on and green. The job waits up to `vmware_host_maint_timeout` for that. A failed host does not stop the others.

The job never powers a VM off and never moves powered-off VMs. It uses the certificate request's maintenance code.

## Audit and report

The job prints the audit line before the first change. It repeats that line at the start of the final report.

```text
AUDIT: SolarWinds - unmanage / re-manage hosts | by operator1 | AAP job 42 | unmanage 4h | dry run: yes | hosts: esx01.example.mil | reason: Planned maintenance
host | node/state | result | why
esx01.example.mil | esx01 | would | would unmanage until 2026-12-01T14:00:00Z
```

- `by`: the AAP user (`awx_user_name`), else `tower_user_name`, else USER, else `unknown`.
- AAP job: `awx_job_id`, else `tower_job_id`, else `-`. Only unmanage shows a duration.
- Each host's result: `done`, `would`, `unchanged` or `failed`.

The job's artifact `ops_action` is for the Operations page. It holds `audit`, `job`, `action`, `duration`, `dry_run`,
`by`, `job_id`, `reason` and `hosts` in order. Each host has `host`, `node`, `result`, `why` and `code`. For VMware,
`node` is the host's state.

The artifact is written before a failed host fails the job. A refused request stops before the report.

## Error codes

| Code | What happened | Fix |
| --- | --- | --- |
| SA-SWNODE-01 | Invalid request or Limit excludes localhost. | Clear Limit. Supply a reason, valid options and hosts within the limit. |
| SA-SWNODE-02 | SolarWinds refused the login (HTTP 401/403), the query failed, SolarWinds was unreachable or the time budget expired. | For a refused login, check the account and its permissions. Otherwise check the SolarWinds connection and time budget. |
| SA-SWNODE-03 | No unique name match. | Supply a unique node Caption or DNS name. |
| SA-SWNODE-04 | Node identity changed before the write. | Verify the node identity and run the job again. |
| SA-SWNODE-05 | The write returned an error. | Check the account's node management rights and the node state. |
| SA-SWNODE-06 | The state after the write differs. | Inspect the node window in SolarWinds before retrying. |
| SA-SWNODE-07 | The cluster could not be read. | Check the cluster name and VMware vCenter credential. |
| SA-SWNODE-08 | SolarWinds login (address, user name or password) did not reach the job. | Use a credential whose type has the Injector configuration in aap/credential_types/solarwinds_manage.yml, with those fields filled. |
| SA-SWNODE-09 | A note was refused or its state is unknown. The account may lack rights to manage nodes, this SolarWinds may not support creating notes, or the reply may be missing or unclear. | Check the node's notes and the account's rights. Set `solarwinds_manage_reason_to: "off"` to keep the reason in the AAP job only. |
| SA-SWNODE-10 | Invalid reason setting. The job stopped before contacting SolarWinds. | Set `solarwinds_manage_reason_to` to `"off"`, `"note"` or `"property"` (with a valid `solarwinds_manage_reason_property` name, matching `[A-Za-z_][A-Za-z0-9_]{0,127}`) and run the job again. |
| SA-SWNODE-11 | Reason notes could not be read or removed. The host result stays the same. | Check the node's notes and the account's rights to read and delete them. |
| SA-SWNODE-12 | Node custom property was not written or not cleared, or its state is unknown. The host result stays the same. | Check that the node custom property exists, is a text property and that the account has node management rights (Allow Node Management Rights). |
| SA-HOSTMM-01 | Invalid request or Limit excludes localhost. | Clear Limit. Supply a reason, valid options and hosts within the limit. |
| SA-HOSTMM-02 | Host or cluster missing or ambiguous, or cluster membership changed. | Check the inventory name and use a unique host or cluster. |
| SA-HOSTMM-03 | Host disconnected. | Reconnect the host in vCenter. |
| SA-HOSTMM-04 | Running VMs cannot move. | Move running VMs safely or restore fully automated DRS and peer capacity. |
| SA-HOSTMM-05 | Entry failed or timed out. | Inspect the maintenance task and host state before retrying. |
| SA-HOSTMM-06 | No connected host would remain outside maintenance. | Leave a connected host outside maintenance in each selected cluster. |
| SA-HOSTMM-07 | Exit refused or failed. | Restore host health and inspect the exit task in vCenter. |
| SA-HOSTMM-08 | Login, connection or inventory read failed. | Check the VMware vCenter credential, connectivity and inventory access. |
| SA-HOSTMM-09 | The account's maintenance privilege on a host is not verified. | Grant the vCenter account Host > Maintenance (Host.Config.Maintenance) on the host. |
