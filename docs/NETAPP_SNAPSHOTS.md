# NetApp snapshots

Open **Operations > NetApp snapshots** to see the last volume-list refresh. The read time and cluster read list tell you which clusters supplied the rows. The portal uses its report database reader. All ONTAP reads and changes run on the controller.

## Set up

1. Use the same inventory for refresh, estimate and delete. Add the cluster management DNS names or IP addresses as hosts in the `ontap_snapshot_clusters` inventory group. The snapshot jobs use these inventory names directly over HTTPS. Sites without that group can still refresh the volume list with `ontap_clusters`. Keep the volume expansion job’s `ontap_clusters` in sync if you use it. Set `netapp_snapshot_min_age_days` and `netapp_snapshot_max_picks` in shared inventory if you change them. Deletion requires the configured minimum (30 days by default) plus one hour on ONTAP’s clock. Values below 30 use 30. The default batch limit is 50, and supported limits are 1 through 50.
2. Run **AAP - set up job templates**. Map the existing `ontap` read credential to the refresh and estimate templates and `ontap_write` to **NetApp - delete snapshots**. The writer needs read access to the cluster version, volume details and space, SnapMirror relationships and policy retention rules, snapshot details and cluster jobs, plus snapshot deletion on the selected volumes. The estimate reader needs advanced access to reclaimable space.
3. Run **Site portal - deploy** with the report database reader. Grant Run using the normal portal runners, run groups or per-template people. Deletion runs directly without an approver.
4. Run **NetApp - refresh volume list** with its ONTAP reader, AAP credential for survey updates and report database writer. Keep its scheduled refresh enabled. With automatic table creation disabled, provision the new table before running the job. See [Report database](REPORT_DATABASE.md).

## Plan and run

Filter the table by cluster, SVM, volume or age. Rows stay in creation-time order. Each eligible checkbox adds one snapshot to the reclaim plan. SnapMirror and SnapVault destinations and snapshots with a label kept by a vault rule show **vault/mirror destination**. When a relationship identifies a consistency group without naming its member volumes, this protection covers its destination SVM. Busy or owned snapshots, replication names beginning with `snapmirror.` or `vserverdr.`, snapshots under the age floor, and snapshots with unexpired SnapLock retention stay in the inventory with their reason.

Across distinct volumes the plan sums the recorded sizes. For multiple picks on a volume it labels the sum **at least**. Choose **Exact total** for ONTAP's timestamped combined reclaimable-space estimate. A missing size appears as **not read (ONTAP 9.9+)**. The observed change in available volume space can differ from an estimate when other writes or deletes occur during the job.

Choose **Delete selected** and confirm the selection. The portal checks every pick against its latest saved inventory. The job deletes oldest first within each volume. It reads each UUID again and checks the name, creation time, owners and retention against the live response’s HTTP Date. An unreadable date prevents deletion. **Check** in AAP previews the plan. A complete refresh updates the eligible choices on each installed snapshot template. An incomplete read preserves the previous choices and records the error in the refresh summary. Each completed job reports the result per snapshot and the change in available space per volume. Confirmed deletions show **deleted - job N** until the next refresh.

## Troubleshooting

| Code | What to check |
| --- | --- |
| SA-SNAP-01 | Inspect the cluster read list and refresh job. Verify the management address, GET permissions and report database credentials. After an upgrade, run the refresh to create and fill the snapshot table. |
| SA-SNAP-02 | The portal refused the selection. Reload the latest inventory, check the age and protection chips, and choose up to the configured batch limit. |
| SA-SNAP-03 | Read the delete job's per-snapshot reason. Check the configured clusters, the live snapshot identity, retention and ONTAP permissions. After a timeout, refresh before retrying. |
| SA-SNAP-04 | Exact total needs ONTAP 9.10.1 or later and advanced read access. Check the estimate job for the affected volume and ONTAP's response. |
| SA-SNAP-05 | The inventory is available, but recent delete results could not be fully read. Check the portal service account's AAP job read access or run the volume-list refresh. |
