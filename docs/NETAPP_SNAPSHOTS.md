# NetApp snapshots

Open **Operations > NetApp snapshots** to see the last volume-list refresh. The read time and cluster read list tell you which clusters supplied the rows. The portal uses its report database reader. All ONTAP reads and changes run on the controller.

## Set up

1. Set `ontap_clusters` in the shared inventory to the HTTPS management addresses as a list or comma-separated text. Refresh, estimate and delete use this same allowlist. No cluster inventory group is needed. Set `netapp_snapshot_min_age_days` and `netapp_snapshot_max_picks` in shared inventory if you change them. Deletion requires the configured minimum (30 days by default) plus one hour on ONTAP’s clock. Values below 30 use 30. The default batch limit is 50, and supported limits are 1 through 50.
2. Run **AAP - set up job templates**. Map the existing `ontap` read credential to the refresh and estimate templates and `ontap_write` to **NetApp - delete snapshots**. Keep Prompt on launch for Variables off. For manual survey runs, set `portal_setup_portal_user` in the shared inventory to the AAP username that owns the portal token. The writer needs read access to the cluster version, volume details and space, SnapMirror relationships and policy retention rules, snapshot details and cluster jobs, plus snapshot deletion on the selected volumes. For the snapshot’s own block usage, grant the refresh reader access to `volume snapshot show` through the ONTAP CLI passthrough. The estimate reader needs advanced access to reclaimable space.
3. Run **Site portal - deploy** with the report database reader. Grant Run using the normal portal runners, run groups or per-template people. Deletion runs directly without an approver.
4. Run **NetApp - refresh volume list** with its ONTAP reader, AAP credential for survey updates and report database writer. Keep its scheduled refresh enabled. With automatic table creation disabled, provision the new table before running the job. See [Report database](REPORT_DATABASE.md).

## Plan and run

Filter the table by cluster, SVM, volume or age. Click an age bar to see its snapshots and their total. **Add to plan** fills the remaining slots with the oldest eligible snapshots in view. Click the bar again or choose **Show all** to clear the age band. Rows stay in creation-time order. Each eligible checkbox adds one snapshot to the reclaim plan. SnapMirror and SnapVault destinations and snapshots with a label kept by a vault rule show **vault/mirror destination**. When a relationship identifies a consistency group without naming its member volumes, this protection covers its destination SVM. Busy or owned snapshots, replication names beginning with `snapmirror.` or `vserverdr.`, snapshots under the age floor, and snapshots with unexpired SnapLock retention stay in the inventory with their reason.

Choose **Delete selected** and confirm the selection. The portal checks every pick against its latest saved inventory. The portal sends a SHA-256 digest of the confirmed picks. The playbook checks it before contacting ONTAP. For a direct AAP survey run, leave the portal confirmation field blank. Only an identified manual launcher other than the configured portal account may omit the digest. The job deletes oldest first across all selected volumes and clusters. It reads each UUID again and checks the name, creation time, owners and retention against the live response’s HTTP Date. An unreadable date prevents deletion. **Check** in AAP previews the plan. A complete refresh updates the eligible choices on each installed snapshot template. A partial snapshot read leaves the refresh job successful with a warning and preserves the previous survey choices. On ONTAP 9.14, wall time can pass a SnapLock expiry before the ComplianceClock does. The copy may appear eligible during that interval, but ONTAP refuses the DELETE. Each completed job reports the result per snapshot and the change in available space per volume. Confirmed deletions show **deleted - job N** until the next refresh.

Known limit: an AAP administrator who edits the delete template while a portal request is launching (survey off, other saved picks with their digest) could make that one job run the saved picks instead; the portal cancels a job whose picks differ, and every pick is still checked live on ONTAP (30 days or older, not protected) before any delete.

## Snapshot size

**Size freed** shows the snapshot’s own blocks as reported by ONTAP’s `volume snapshot show`. If that size is unavailable, the page uses the REST size and marks it **max**. A total containing a REST size reads **up to**. If neither source supplies a size, the total reads **not read (ONTAP 9.9+)**.

For CLI sizes, the plan sums the sizes across volumes. When several snapshots share a volume, deleting them together can also free shared blocks, so their sum reads **at least**. Choose **Exact total** to read ONTAP’s combined reclaimable-space estimate for the selection. Concurrent writes and deletes can affect the observed change in available volume space.

## Troubleshooting

| Code | What to check |
| --- | --- |
| SA-SNAP-01 | Inspect the cluster read list and refresh job. Verify the management address, GET permissions and report database credentials. After an upgrade, run the refresh to create and fill the snapshot table. |
| SA-SNAP-02 | The portal refused the selection. Reload the latest inventory, check the age and protection chips, and choose up to the configured batch limit. |
| SA-SNAP-03 | Read the delete job's per-snapshot reason. Check the configured clusters, the live snapshot identity, retention and ONTAP permissions. After a timeout, refresh before retrying. |
| SA-SNAP-04 | Exact total needs ONTAP 9.10.1 or later and advanced read access. Check the estimate job for the affected volume and ONTAP's response. |
| SA-SNAP-05 | The inventory is available, but recent delete results could not be fully read. Check the portal service account's AAP job read access or run the volume-list refresh. |
