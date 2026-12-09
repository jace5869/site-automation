# Containers

## Set up

1. Run **AAP - set up job templates**. **Podman - fleet inventory** needs a Linux Machine credential with become and the Report database credential. The EE needs PyMySQL. Set its Limit to the Podman fleet, and schedule it every five minutes (Europe/Berlin).
2. **Podman - container action** needs the same Machine credential. Its survey takes one inventory host, owner, container, action and log line count. Keep Variables and Limit prompted. Grant the portal account Execute on the template. Restrict direct AAP Execute to trusted operators.
3. Run **AAP - set up portal actions** to install the ACT triage workflow. Configure ACT's model and AAP credentials as for other findings.
4. Run **Site portal - deploy** with the Report database reader. Open **Operations > Containers** after the first inventory finishes. Readers can browse. Portal administrators with the applicable template run permission can launch actions.

The writer creates InnoDB tables podman_run, podman_owner, podman_container, podman_image, podman_volume and podman_event. Grant the writer CREATE, ALTER, REFERENCES, SELECT, UPDATE, INSERT and DELETE and the reader SELECT. Child rows expire with their run. Default retention is seven days. The Events tab reads up to 500 retained events for the exact host, owner and container ID. The fleet table represents the latest completed snapshot. Use a single schedule covering the whole fleet.

The collector reads root, active rootless Podman owners and any extra users listed in podman_inventory_users (empty by default). Rootless jobs use the owner's local runtime directory. Command lines show only the executable basename and argument count. Environment names are kept in the inspect summary. Inventory skips application logs. It stores only the latest health check’s exit code, never its output text. A grey host or owner may be unreachable. Disk limits are planning limits in GiB. Set podman_inventory_users, podman_inventory_keep_days, podman_inventory_interval_minutes and the image and volume limits in inventory. Match the displayed interval to the AAP schedule.

## Actions

| Button | Operation | Approval |
|---|---|---|
| Start | Start a stopped, exited or created container by ID | No |
| Logs | Read the last 100 lines by default, up to 1000 | No |
| Inspect | Read selected inspect fields, including environment names | No |
| Ask ACT | Explain evidence from the selected inventory job and container | No |

Stop, restart and image cleanup come in a later release (they need an approval AAP itself verifies).

Logs shows the container's log lines (scrubbed for common secret forms, best-effort). They are in that AAP job's output like any job's output: give the Logs action and the AAP job read access only to people allowed to see the application's logs.

Check mode previews the requested command. Each launch has a job link. Logs and inspect return the podman_result job artifact. ACT retrieves the finding from the inventory job in AAP. Keep reporting jobs long enough for triage.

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
