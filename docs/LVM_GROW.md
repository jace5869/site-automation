# Grow a Linux volume

Use **Actions → Linux → Grow a Linux volume** or **Grow volume** on a Linux disk finding.
Select one host such as `app01.corp.example.mil`. A finding supplies the host and preselects
the mount from the original report. Follow the check job link while the portal reads the layout.

## Linux - volume layout check

The check reads `lsblk`, `pvs`, `vgs`, `lvs` and `findmnt` as JSON on the host.
Its `lvm_layout` artifact lists volume groups, physical volumes (PVs), mounted filesystems and
reasons for excluded choices. Free extents belong to the whole volume group. For example, if
`rootvg` has 3 GiB free and another 20 GiB usable at the end of its disk, its volumes share
23 GiB. Choosing all of it for `/var` leaves none for `/home`.

The guest must already see any increase made in vCenter. Only the last partition can use
an unpartitioned tail. A whole-disk PV needs only `pvresize`. The check accounts for extent
rounding and GPT space. It excludes boot mounts, swap, non-LVM filesystems, unsupported
filesystems, nonstandard or read-only LVs and groups without room.

## Linux - grow volume

The portal sends one inventory host as `target` and Limit, the selected `lvm_mount`, and
`lvm_grow_gib`. **Max available** sends 0. **Less** accepts whole GiB from 1 through the
available whole GiB. The portal verifies both choices against the completed check job.
The first step of workflow 54 checks the selected device and room again and publishes
the plan on Jobs. Review the host, mount, projected usage and commands before approving.
Denial or an eight-hour timeout leaves the host unchanged.

The grow step requires its own workflow's plan. Check mode previews it. Run reads the layout
under a host lock. If existing free space suffices it skips disk changes. Otherwise it runs
`growpart DISK N` where needed, then `pvresize PV` and checks the resulting space. It uses
`lvextend -r -l +100%FREE` for Max or `lvextend -r -L +3G` for a 3 GiB increase, followed by
`df -h` and a fresh layout check. The filesystem grows online. Usage after growth is an estimate.
A completed extension invalidates the plan, so replay cannot add the same amount twice.

The host needs privilege escalation, util-linux, lvm2, the growth tools for xfs or ext4
and, for partition growth, growpart. Since 1.179.3 the grow installs cloud-utils-growpart from the host's own repos when it is
missing (`lvm_install_growpart: false` turns that off). With no repo it does what growpart does with util-linux alone:
`sfdisk --no-reread --force -N N DISK` moves that one partition's end (start, type and ID kept), then `partx --update`
tells the kernel. Either way the partition ends 33 sectors before the disk end, where growpart ends it. The portal account needs Execute on the
check and workflow and Approve on the workflow to decide there. The check uses the AAP
credential to read a referenced finding. Both templates must use the same inventory.

## Troubleshooting

### SA-LVM-01

The job lacks one exact host or the plan belongs to another request. Start again from Actions
and use the approved workflow. The grow template alone has no approved plan.

### SA-LVM-02

The selected mount is missing or ineligible. Check the **Not offered** reason and the current
mount table. For a finding, refresh the Linux disk report.

### SA-LVM-03

The device or room changed. Compare the latest layout with the plan. A partition or PV may
already have grown. Verify the current sizes, then request a new plan and approval.

### SA-LVM-04

The size is missing, fractional, negative or too large. Pick Max or a whole number within
the displayed range.

### SA-LVM-05

A command or the host lock failed. Read the failed task in the AAP job output. Check privileges,
installed tools and the partition table. Compare LV and filesystem sizes before retrying,
especially if the filesystem resize failed after the LV grew. No step shrinks or rolls back a disk.
Since 1.179.1 the partition start comes from `/sys/class/block/<partition>/start`, because `lsblk` before
util-linux 2.38 (RHEL 8 and 9) has no START column (`lsblk: unknown column: START,...`).
Since 1.179.2 the partition table type comes from `blkid -p -o value -s PTTYPE /dev/<disk>`, because `lsblk` on RHEL 8
(util-linux 2.32) has no PTTYPE column (`lsblk: unknown column: PTTYPE,...`). Works on RHEL 8, 9 and 10. RHEL 7 is not
supported: its `lsblk` and `findmnt` have no JSON output (`lsblk: invalid option -- 'J'`).
`growpart unavailable - install cloud-utils-growpart`: no growpart, and no sfdisk or partx either. Run
`dnf install cloud-utils-growpart` on the host, then run the workflow again. Nothing was changed: the tools are checked
before the first command.

### SA-LVM-06

The layout was incomplete. Check the reporting commands and their JSON fields on the host.
Correct any missing device information and rerun the read-only check.
