# Containers

## Set up

1. Run **AAP - set up job templates**. **Podman - container inventory** needs a Linux Machine credential with become and the Report database credential. The EE needs PyMySQL. Set its Limit to the Podman fleet, and schedule it every five minutes (Europe/Berlin).
2. **Podman - container action** needs the same Machine credential. Its survey takes one inventory host, owner, container, action and log line count. Keep Variables and Limit prompted. Grant the portal account Execute on the template. Restrict direct AAP Execute to trusted operators.
3. For live questions, attach the ACT model key credential to **Site portal - deploy**. See [Ask ACT](PORTAL_ASK_ACT.md#container-evidence).
4. Run **Site portal - deploy** with the Report database reader. Open **Operations > Containers** after the first inventory finishes. Readers can browse. Portal administrators with the applicable template run permission can launch actions.

The writer creates InnoDB tables podman_run, podman_owner, podman_container, podman_image, podman_volume and podman_event. Grant the writer CREATE, ALTER, REFERENCES, SELECT, UPDATE, INSERT and DELETE and the reader SELECT. Child rows expire with their run. Default retention is seven days. The Events tab reads up to 500 retained events for the exact host, owner and container ID. The fleet table represents the latest completed snapshot. Use a single schedule covering the whole fleet.

The collector reads root, active rootless Podman owners and any extra users listed in podman_inventory_users (empty by default). Rootless jobs use the owner's local runtime directory. Command lines show only the executable basename and argument count. Environment names are kept in the inspect summary. Inventory skips application logs. It stores only the latest health check’s exit code, never its output text. A grey host or owner may be unreachable. Disk limits are planning limits in GiB. Set podman_inventory_users, podman_inventory_keep_days, podman_inventory_interval_minutes and the image and volume limits in inventory. Match the displayed interval to the AAP schedule.

## Actions

| Button | Operation | Approval |
|---|---|---|
| Start | Start a stopped, exited or created container by ID | No |
| Logs | Read the last 100 lines by default, up to 1000 | No |
| Inspect | Read selected inspect fields, including environment names | No |
| Ask ACT | Ask live about visible containers or the open container and its current pane | No |

Stop, restart and image cleanup come in a later release (they need an approval AAP itself verifies).

Logs shows the container's log lines (scrubbed for common secret forms, best-effort). They are in that AAP job's output like any job's output: give the Logs action and the AAP job read access only to people allowed to see the application's logs.

Check mode previews the requested command. Each launch has a job link. Logs and inspect return the podman_result job artifact.

**Ask ACT** or **Alt+A** opens the live panel for any Containers reader. With a container open, choose Logs or Inspect and wait for output before asking about it. Those buttons run their own jobs. Asking starts no job. Review **What is sent** before sending. With the container closed, ACT sees the visible host summaries and container cards.

The separate **ACT - triage finding** workflow remains available from Actions. Run **AAP - set up portal actions** to update [workflow 44](WORKFLOWS_AND_SCHEDULES.md#44-act---triage-finding-on-demand-from-the-site-portal).

## Performance (PCP)

The five-minute **Podman - container inventory** job reads each reachable host’s local pmlogger archives as root. The first read and catch-up after a gap cover up to `podman_inventory_perf_backfill_hours` (24 by default). Minute averages share the inventory retention period. Repeating a read updates the same minute.

Open **Operations > Containers**, choose a host and select **Performance**. The last hour shows minute points. The 24-hour and seven-day views average five and thirty minutes respectively. Hover over a chart to see its sample time in Berlin and its value. Host CPU usage is the share of CPU time spent outside idle, including niced work. I/O wait is also shown separately. A core-count change leaves a gap for that interval. Memory used is total minus available. Cached memory can overlap available memory. Network totals cover physical interfaces. Disk and network charts use the site's configured limits in MB/s. Filesystems show the latest usage per device, labeled by mount when available, with marks at 80% and 90%.

Container stacks show one hour of host CPU and memory. A rootful container’s Overview shows history for that container ID when the archive includes the Podman PMDA metrics. Rootless performance is unavailable. The chart shows the sample time separately from the AAP read time so an old archive stays visible as stale.

To start collecting, open **Linux - PCP enable** in AAP, select the hosts and confirm installation. Choose whether to install the Podman PMDA on hosts with Podman. Check previews the work. Run uses the configured package repositories and enables pmcd and pmlogger. Allow an archive sampling interval and the next inventory read. If host charts work but container charts are empty, check that the host's pmlogger configuration records the Podman metrics.

## Troubleshooting

| Code | Fix |
|---|---|
| SA-PODINV-01 | Verify the inventory host and SSH Machine credential. |
| SA-PODINV-02 | Verify Podman, become permissions and the owner's active runtime directory. A failed component is named in the host details. |
| SA-PODINV-03 | Check database credentials, TLS, PyMySQL and table grants, then rerun inventory. |
| SA-PODINV-04 | Select an exact host and owner, a valid container and 1–1000 log lines. |
| SA-PODINV-05 | Read inventory again and verify the owner and container ID before retrying. |
| SA-PODINV-06 | Owner skipped. Use an existing lowercase account beginning with a letter or underscore, at most 32 characters. |
| SA-PODINV-07 | The host read is partial. Check process access for rootless owner discovery. |
| SA-PODINV-08 | Events gap. Repair cursor database access. A failed cursor read collects the last 15 minutes. |
| SA-PODINV-09 | Remove reserved variables beginning with `_pi_` from launch or inventory variables. |

### SA-PCP-01

The job names the setup task that failed. Check whether the configured host repositories provide `pcp`, `pcp-system-tools` (holds `pmrep`, which the charts read with) and the optional `pcp-pmda-podman`. "Cannot download, all mirrors were already tried" or a timeout while `dnf` lists the package means the mirror lists it without serving the file (Satellite: AppStream download policy "On Demand" on a closed network; set it to Immediate, sync, publish). Check also whether the machine credential can become root, and the journals for pmcd and pmlogger. Correct the reported cause and rerun **Linux - PCP enable**.
