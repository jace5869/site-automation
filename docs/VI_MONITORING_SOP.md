# SOP: monitoring VMware and NetApp

Open **Operations > VI & NetApp**. For storage terms, see chapter 13.

## 1. The page at a glance

<!-- figure:vi_sop_overview -->

| Part | What it shows | What a click does |
|---|---|---|
| **Overview** | Health and problems | Opens the daily view |
| **VMware** | Compute and storage | Lists hosts and datastores |
| **NetApp** | Storage and copies | Lists pools, volumes and copies |
| **Right-sizing** | VM recommendations | Opens the last report results |
| **Right now** | Overall verdict | Read only |
| **Gauges** | Health against limits | Opens an item or tab |
| **Needs attention** | Problems, worst first | Opens **Details** |
| Volume warnings | Volumes at or above warning limits | Filters **NetApp** |
| **Pinned** | Team watch list | Opens details |
| **Centers** | Health by center | Jumps to a center |
| **How the parts hang together, live** | Layers by center | Opens lists or problems |
| **Where the old controls went** | Moved tools | Expands the list |
| Feed line | Age and gaps | Opens unread sources |
| **Find host, VM, datastore, volume…** | Matches | Opens details |
| **Guide on** / **Guide off** | Current setting | Toggles explanations |
| **Help** | Page summary | Opens SOP links |
| **Sources** | Live systems | Opens read status |
| **Hidden and ignored** | Team exclusions | Opens rules and history |
| **Hide** | Row control | Opens choices |
| **TV view** | Wall display | Opens wall view |
| **More** | Page tools | Opens menu |
| **Reports** | Available reports | Opens selected area |

## 2. How to check the page each day

1. Open **Overview**. Clear the center **Filter** with **×**. Check the feed age before trusting green gauges.
2. Read **Right now**. **Action needed** signals critical problems, **Watch** signals warnings and **Not fully read** means coverage is incomplete. Scan **Gauges**, **Centers** and **Pinned**. Check the hidden count for critical items.
3. Start with the first critical row in **Needs attention**. Check impact before acknowledging it. Review **Being worked** for work already underway.
4. Open **other warnings to plan this week** and **housekeeping**. Recheck the affected item after the next read.

### Once a week

1. Check **VMware > Fleet checks** for build differences, certificates and alarms.
2. On **NetApp**, check **Days to full** for space estimates. Review **ONTAP versions**, **EMS alerts** and **Latency**.
3. Review exclusions under **Ends soon** and the latest **Right-sizing** results.

## 3. How to find and filter

### Find an item or narrow the page

1. In **Find host, VM, datastore, volume…**, type at least two characters. Combine words from the name, type, center or service. Pick a match or use arrows and **Enter**. A VM opens its host. Picking clears the box. Otherwise erase the text.
2. Under **More > Center**, pick a center or **No center (unmatched names)** when offered. This narrows search results, gauges, lists and **Right-sizing**. The headline still covers all centers.
3. **Needs attention** uses that same center. **Show** with a number opens group members. **Close** folds them. Click the volume warning group title to list just those warnings on **NetApp**.
4. Click **×** on **Filter** or choose **More > All centers**. Check list filters separately.

### Filter the NetApp list

<!-- figure:vi_sop_filter -->

1. In **NetApp > Aggregates and volumes**, type part of a name in **Search volume, SVM, aggregate, datastore**. Cluster names work too.
2. Narrow **All centers**, **All aggregates** or **All SVMs**. Changing the list center resets the aggregate and SVM.
3. Change **Any state** to **At or over a limit**, **Critical**, **Warning**, **OK**, **Not read**, **Pinned** or **Ignored (grey)**. State chips are shortcuts. Click the selected chip again to clear it. **Hidden** opens the exclusions list.
4. Click **Clear filters** to reset the list. **At or over a limit** now shows up to ten volumes first. Expand the rest with **Show**, then fold with **Show only the first 10 volumes**.
5. Copy the address while **Filter results** is open. The URL keeps the list search, menu choices and warning filter under `#netapp/list/`. Changing the top search or center does not update the URL. An existing `?q=` or `?site=` can reapply on reload.

### Group the VMware list

1. Open **More > Group by …**. Choose **Cluster**, **Name** (ignore trailing numbers), **Word rules** or **Words + own** (shared groups first).
2. Set **Order** to **Worst first** or **Settings order**. Restore **Center (default)** or click **Hide bar** for the normal sections. This browser remembers grouping and order.
3. **Edit groups…** shows shared groups. Portal admins can choose a grouping, click **Select to group**, tick hosts or datastores, enter **New group name** and click **New group…**.

### Filter Right-sizing

1. Choose **Cluster**, **History** or **Confidence**, or enter a **VM or service**. In **Lanes**, click a cluster bar to filter and again to release. Switching lanes resets those three menus but keeps search text.
2. **Map** and **Table** start with **Verdict** set to **To change** (too big, too small or limited). Choose **All verdicts** to include the rest. Drag around dots on **Map** to narrow the list. Click **×** on **Picked on map** to release it.
3. **Clear** resets the filters to defaults, including **To change**. In **Lanes** or **Map**, reset **Order** to **Most freed first** separately. The browser remembers **View**. The URL does not save these filters.

### Check the other lists

1. In **Hidden and ignored > Objects**, choose **Hidden**, **Ignored**, **Critical** or **Ends soon** (today through seven days ahead). **All** resets the list.
2. In **Sources**, choose **vCenters**, **NetApp** or **Needs you** for problems. Return to **All**.

## 4. How to follow the storage chain both ways

On **Overview**, turn the guide on. In **How the parts hang together, live**, a box opens a list and a problem badge opens details. For individual links use **Where it sits**.

### From an aggregate to hosts and VMs

1. In **NetApp > Aggregates and volumes**, click the aggregate name. Its volume count in the list expands the rows below it. Without filters, volumes over a limit appear separately above.
2. In the aggregate panel, find **Volumes in it**, fullest first. Read **Datastore** beside each volume. Click a volume name.
3. Check **Datastore** for all known names. In **Where it sits**, click a datastore box. The picture shows up to three datastores. Use the top search for the others. **no datastore** means there is no linked datastore to open.
4. **Mounted on** gives a host count. Under **VMs on it**, read each VM's service and host where available. Find that host by name. Check **Datastores it mounts** to confirm the path.

### From a datastore to the aggregate

1. Open **VMware > Datastores**. Expand **show them** or **show it** for folded rows. Read **Volume / aggregate** and click the datastore name. In the compact **Datastores by group** list, go straight to the name.
2. Check **Backed by** for the volume, pool and cluster. In **Where it sits**, click the volume to check **SVM** and **snap reserve**, then the aggregate to check free space and **Expand limit** when shown.
3. Stop at **no volume match**, **Not verified** or **no volume read**. An unnamed aggregate can show **not read**. Check **Sources** and **Hidden and ignored**. An excluded volume also breaks the displayed link.

## 5. How to read a problem and decide

<!-- figure:vi_sop_problem -->

1. Click **Details**. Read **Next step** and **What it hits**. Look for **P1** services, domain controllers and related warnings.
2. Check **Where it sits** if present. Expand **raw alerts behind this row** for evidence and age.
3. Read **Guide** sections **What this means**, **Check first** and **Then**. Do the checks before deciding on a change. **Ask ACT about this** fills in a question about the row.
4. When offered, **Maintenance mode** and **Unmanage / Re-manage** open host forms. Check **Action**, **Duration** if shown and **Reason / ticket** before **Run action**. **SnapMirror page** opens copy monitoring.
5. To flag a misleading finding, choose **Feedback**, then **Useful**, **Wrong** or **Noisy**. Add context and click **Send feedback**. Admins can use **Open the feedback log** or **More > Feedback log**. Use **Back** to return.

## 6. Acknowledge, Hide, Ignore

| Effect | **Acknowledge** | **Hide** | **Ignore** |
|---|---|---|---|
| Problem | Moves to **Being worked** | Leaves open list | Leaves open list |
| Storage row | Unchanged | Removed | Stays grey |
| Red counts and center cards | Problem excluded | Problem excluded | Problem excluded |
| **TV view** problems | Omitted | Omitted | Omitted |
| Gauges | Live readings stay | Exclude affected storage and copies | Same as **Hide** |
| E-mail reports | Unchanged | Unchanged | Unchanged |
| Scope and right | Team, **Hide** | Team, **Hide** | Team, **Hide** |
| Duration | Until undone, worse or cleared | Through end date or ongoing | Same as **Hide** |

E-mail reports still list these objects. A gauge can stay red after acknowledgement. Missing reads still matter. A host exclusion covers load, certificates and SolarWinds findings. A snapshot finding can be excluded while its volume stays visible.

### Mark work underway

<!-- figure:vi_sop_attention -->

1. Click **Acknowledge** on a row or whole group in **Needs attention**. For part of a group, click **Show**, tick members and click **Acknowledge ticked**. Select up to 100 at once.
2. Add an optional note of up to 60 characters. Click **Save**. **Being worked** shows who, when and the note. **Always shown** allows acknowledgement only.

### Hide or ignore one or more items

<!-- figure:vi_sop_hide -->

1. Click **Hide** on the row or group. Choose **Hide or ignore this one** if offered. For selected members use **Hide ticked**. Protected findings stay open.
2. For storage, use **Hide** on a datastore, aggregate, volume or LUN, or **Hide or ignore** in details. Find LUNs under **LUNs on it** in volume details. On **NetApp**, tick rows and choose **Hide or ignore**.
3. Choose **Hide** for clutter or **Ignore** to keep readings visible. Hiding an aggregate normally hides its volumes. Ignoring just the aggregate leaves volumes counted. LUNs inherit the volume choice unless overridden.
4. Select **Why**. Add a note for **Other**. Under **Until**, choose a period, **Pick a date** and **End date**, or **No end date**. A broken-off copy requires an end date within 30 days.
5. Leave the return switch on to see critical changes. Click **Save for the team**. For a pin, choose **Ignore** or use **Unpin and hide**, then **Confirm: unpin then hide**. This also needs **Pin**.

### Cover future matches

1. Open the hidden count beside the tabs or **Nothing hidden**. Choose **Rules > + Add a rule**. Shortcuts include **Hide all N like this** on problems and **Make these N a rule** on matching lists.
2. Pick the scope, such as all volumes on one SVM or a name prefix. Check the preview. Set the same choices and click **Save the rule for the team**. A direct choice wins over a rule. The first matching rule wins among rules.

### When things come back into view

1. In **Being worked**, click **Undo** for one problem or **Undo all** for a group. Open problems return to **Needs attention**.
2. Acknowledgement ends if priority rises, usage rises by at least two percentage points or the group grows. The row shows why. **History** records **Acknowledgement ended: got worse**.
3. When all contributing reads confirm the problem has cleared, **History** records **Acknowledgement ended: problem gone**. A recurrence starts open. Recovery alone does not cancel **Hide** or **Ignore**.
4. The day after the end date, the entry or rule expires. **History** shows **End date passed**. The item counts again unless another exclusion applies.
5. With **Bring it back if it turns critical** on, a critical item returns and counts with **Back: critical**. When the trigger clears, the exclusion resumes. A missing read cannot confirm recovery.
6. For an already critical problem, **Bring it back if it gets worse** checks the same increases as acknowledgement. A different critical finding also brings it back.
7. With the switch off, critical items can stay excluded. The header and **TV view** warn how many. In **Rules**, switch **Stays if critical** to **Back if critical** to restore them.
8. Protected alarms such as host down still appear. Stale or unknown items bypass exclusions. So does a broken-off copy without a valid short end date.
9. Use the six-second **Undo** after saving, or **Objects > Bring back** on one or several ticked entries. Changing **Hide** to **Ignore** restores the row in grey.
10. **Remove rule** releases its matches. A renamed item can stop matching a prefix. Check for other rules. Rules skip pins marked **Pinned, kept** until unpinned.
11. For an inherited choice click **Bring back only this one**. For a rule, open **Not this one** and select the item. **Exception** keeps it visible. **Bring back** on the exception removes it.
12. If the server cannot read saved choices, it uses an empty list. Look for **Hide list unavailable**.

Review team changes, acknowledgements, expiry, automatic critical returns and renewals in **Hidden and ignored > History**.

## 7. Where to expand a volume and clean up snapshots

For general links, look below **NetApp > Replication** for **NetApp snapshots page** and the expansion link. Aggregate details also offer general links. A storage problem may offer either action. Always verify the target.

### Expand a volume

1. Check the aggregate's free space and **Expand limit**. Open the volume or its matched datastore. **Expand: run NetApp - expand volume** needs permission to run the expansion job, a fresh volume, an unblocked aggregate and one matching current job choice.
2. The targeted link opens **Actions > Confirm** with the volume selected. Verify the target and requested size. Keep **Job type** on **Check - the plan only, nothing is changed**. Click **Run** to get the plan.
3. Review the plan. To change storage, reopen the form and explicitly select **Run - the job does its work** if offered. Check the values again before **Run**. This launches a job directly, without a workflow approval.
4. Check job status, then refresh the page. Verify volume size, aggregate free space and datastore capacity.

### Clean up NetApp snapshots

1. **NetApp snapshots** in volume or matched datastore details opens the snapshots page filtered by cluster and volume. It needs access to that page.
2. Tick eligible snapshots. Check the SVM, volume, names and age. Leave protected copies alone. **Exact total** runs a reclaim estimate when allowed and several picks share a volume.
3. **Delete selected** requires permission to run the deletion job. Review the confirmation list before agreeing. Confirm again if prompted. Confirmation submits a job that checks retention and ownership.
4. Check deleted, skipped and failed results and **Space freed**. Recheck volume free space and **snap reserve**.

## 8. Right-sizing

1. Open **Right-sizing** to compare assigned CPU and memory with usage. The tab reads saved **VM - right-sizing report** results. Hidden VMs are omitted. Ignored VMs stay out of totals. Nothing here resizes a VM.
2. Open a row for limits, history source and days. The vCenter collector takes priority each day. Aria Operations fills gaps. **History** also distinguishes **Collector + Aria**, **vCenter averages** and **No history**.
3. Choose **View > Lanes** to decide what to do.

| Lane | Meaning | Next step |
|---|---|---|
| **Give back** | More resources than needed | Review proposed cuts |
| **Add** | Repeated busy days | Check cluster room |
| **Check first** | Limit, CPU wait or memory concern | Read the reason and check host or guest |
| **Held by Aria** | Aria days lack CPU ready, ballooning and swap | Defer cuts |
| **Waiting for history** | Too few days | Wait for more readings |
| **No action** | About right | Leave unchanged |

### Compare and refresh

1. On **Map**, hover or focus a dot to compare CPU and active memory p95. Use **Table** to compare VMs by cluster and sort by column.
2. Tick VMs and click **Copy as ticket text**. The selection spans filters. **Untick all** resets it.
3. **Stale** means over 36 hours old. Run the full **VM - right-sizing report** with a **Report database** credential. Restricted runs or missing VM identifiers leave the last full results in place. Click **Refresh** or **Check again** to reread the database.

## 9. Pins

1. With **Pin** access, click **Pin** on a datastore, aggregate or volume. It joins the team watch list. Click **Pinned** again to remove it.
2. On **NetApp**, tick several rows and click **Pin** or **Unpin**. **Clear ticks** cancels the selection.
3. Under **Overview > Pinned**, click **Arrange**, use the arrows or drag to reorder, then click **Done**. Use **Unpin** to remove a **Not found** entry.

## 10. Sources

<!-- figure:vi_sop_sources -->

1. Open **Sources > Details** for the last read and origin. **Settings** entries are locked. **Not in e-mail reports** identifies live-only sources.
2. Changes require **Sources** access. On portal entries, **Test again** copies the login from AAP again and tests it. Confirming **Remove…** stops reads and leaves the AAP login.
3. **+ Add a vCenter or NetApp** opens the source form. **Read again** refreshes logins. **Test** with **New login** stores the credential in AAP. A passed test enables **Add**, which starts the first read.

## 11. Wall screen, sharing, reports and Help

1. Click **TV view** for gauges, problems, center lights and up to eight pins. When there are more, the worst come first. **Exit TV view** returns.
2. Use **More > Share to Teams** for the summary or **Share to Teams** in details for one item.
3. **VMware reports** and **NetApp reports** open the corresponding **Reports** area when available.
4. **Help** opens **How to read this page**. Choose **SOP: how to use this page** or **SOP as a PDF**. **Guide off** turns explanations on. **Guide on** turns them off.

## 12. When data looks old or shows Not read

1. Hover over **feeds not read** for age and reason. Click it to open **Sources**. Treat missing readings as unknown.
2. Use **More > Refresh now** or **Retry now** after a failure. Check the read time again.
3. **Pause auto-refresh** holds the display. **Resume auto-refresh** restarts 45-second updates. An open form or ticked members in **Needs attention** can hold automatic updates for five minutes. The timed refresh drops the form and ticks.

## 13. Reference tables

### What the words mean

| Word | Meaning |
|---|---|
| Aggregate | NetApp disk pool holding volumes |
| Volume | Slice of a pool that NetApp shares |
| LUN | Block disk presented to hosts over iSCSI or Fibre Channel |
| Datastore | Storage VMware gives VMs |
| SVM | Storage virtual machine that owns volumes and exports |
| SnapMirror copy | Replica of a NetApp volume |
| Cluster | Group of ESXi hosts that cover for each other |
| Host | ESXi server running VMs |

### Gauges

| Gauge | Green means | Look when |
|---|---|---|
| **Hosts up** | None down | Host disconnects |
| **Room for a failure** | Multi-host clusters have a spare | Spare capacity lost |
| **Busiest cluster** | Below limits | CPU or memory high |
| **Fullest datastore** | Below warning limit | Usage reaches limit |
| **Fullest aggregate** | Below warning limit | Pool fills |
| **NetApp disks** | Healthy | Node needs a disk |
| **Takeover ready** | Partners ready | Takeover off |
| **Copies on time** | Current | Late or broken |

### States

| State | Means | Do |
|---|---|---|
| **Critical** | Urgent problem | Check impact now |
| **Warning** | Risk developing | Plan work |
| **Housekeeping** | Lower priority | Review weekly |
| **OK** | Inside limits | Monitor |
| **Not read** | Missing reading | Check source |
| **None here** | No items | Check scope |
| **Maintenance** | Host in maintenance | Confirm planned work |
| **Down** | Host unavailable | Check console |

### What to check first

| What you see | Check first |
|---|---|
| Host down | Power, hardware lights and VM restarts |
| Datastore unreachable | Host access and storage state |
| Space low | Growth and snapshot reserve |
| Copy late | Transfer and schedule |
| Disk failed | Spares and rebuild progress |
| No spare host | Missing hosts and maintenance |

## 14. Change record

| Version | Date | What changed on the page | SOP chapters changed |
|---|---|---|---|
| 1.205.2 | 2026-12-30 | Help links to one SOP | 1–14 |
| 1.205.1 | 2026-12-30 | Right-sizing tab | 1, 2 |
| 1.205.0 | 2026-12-30 | None | None |
| 1.204.2 | 2026-12-30 | VMware tab refresh, maintenance host | None |
| 1.204.1 | 2026-12-30 | Ask ACT window: move, resize | None |
| 1.204.0 | 2026-12-30 | Needs attention: Acknowledge, Hide, groups | 1, 7 |
| 1.203.0 | 2026-12-29 | Faster Ask ACT; how-to SOP | 1–12 |
| 1.201.0 | 2026-12-29 | Feedback button in the page head | 2 |
| 1.200.0 | 2026-12-29 | Links to VMware, NetApp reports | 1, 9 |
| 1.199.0 | 2026-12-29 | Hide, rules, LUN list, history | 1–3 |
| 1.198.0 | 2026-12-28 | Sources panel | 1–3 |
| 1.197.0 | 2026-12-28 | Short SOP, Help link | 1–3 |
| 1.194.0 | 2026-12-28 | Shared pins, volume list, events | 2 |
| 1.191.1 | 2026-12-28 | Own finder/list, Ask ACT on problems | None |
| 1.191.0 | 2026-12-27 | Ask ACT storage and likely causes | None |
| 1.189.1 | 2026-12-27 | Old wall links open VI & NetApp | None |
| 1.189.0 | 2026-12-27 | Overview, gauges, tabs, help, wall | 1–10 |

Every release that changes the page adds a row here. A test checks it.
