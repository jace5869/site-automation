# SOP: monitoring VMware and NetApp

Open **Operations > VI & NetApp**.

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

### Find your task

| Task | Chapter |
|---|---|
| Check gauges, fleet, events or copies | 2 |
| Find, filter or group | 3 |
| Trace a VM or storage | 4 |
| Check impact or run a host action | 5 |
| Ask ACT or send feedback | 5 |
| Acknowledge, hide or restore | 6 |
| Check who changed what | 6 |
| Expand storage or check snapshots | 7 |
| Review VM sizing | 8 |
| Manage pins | 9 |
| Check sources | 10 |
| Hand over, share or display | 11 |
| Check old readings | 12 |
| Look up terms and states | 13 |

## 2. How to check the page each day

1. Open **Overview**. If **Filter** shows a center, click its **×** so the page covers all centers. Then check how old the feeds are (chapter 12).
2. Read **Right now**. **Action needed** means something is critical, **Watch** means there are warnings, and **Not fully read** means some readings are missing. Then scan **Gauges**, **Centers**, **Pinned** and the count of critical items that are still hidden.
3. Start with the first critical row in **Needs attention**. Before you acknowledge it, check what it hits and whether it is already under **Being worked**.
4. Expand **other warnings to plan this week** and **housekeeping**. After the page refreshes, check them again.

### Read a gauge

1. Compare the percentage with the outer band. The band turns amber at the warning limit and red at the critical limit. Live gauges take their limits from the portal settings, or from the defaults. Aggregate readings from the reports use the limits of the report run.
2. Grey can mean that readings are missing or that a host is in maintenance; the caption tells you which. Click the gauge to open the item or tab behind it.

### Check the fleet weekly

1. In **VMware > Fleet checks**, compare **ESXi builds** with the most common build. When a link is shown, follow it to see the differences.
2. Check the days left under **Certificate**. Click that line to see the vCenter **Version**, **Services** and **Clusters**.
3. Scan the counts for **Orphaned VMs**, **Host alarms in vCenter**, **Unmanaged in SolarWinds** and **Planned maintenance**.
4. Review **Ends soon** (chapter 3) and **Right-sizing** (chapter 8).

### Check space, speed and recent events on NetApp

1. **Days to full** is an estimate at the current rate of growth. Hover over it to see the daily growth; a dash means there is no estimate. To compare growth with free space, open the datastore or volume.
2. Compare **Latency** (in milliseconds) with its warning and critical limits. When the page shows them, also check the volume's **IOPS** and **MB/s**.
3. **EMS alerts** lists events for the hours shown. Check the unread clusters, and each event's time, node and repeats. Expand **ONTAP message** to read the original text.
4. Click a node under **Nodes and disks** to see **takeover**, spares, rebuilds and alerts. From there, follow **Aggregates** to the node's pools.
5. Under **ONTAP versions**, **DRIFT** marks a cluster whose version differs from the most common one.

### Check SnapMirror

1. In **NetApp > Replication**, compare each copy's **lag** with its limit. **Lagging** means the lag reached a threshold or is more than twice the schedule interval. **Broken off** means updates have stopped. Expand **show it** or **show them** to see the healthy copies.
2. Click the destination under **Copy (route)** and check **From**, **To** and **State**. For a copy with a problem, look under **The copy** for **Why**, if it is shown.
3. **SnapMirror page** opens the separate copy monitoring page.

## 3. How to find and filter

### Find an item or narrow the page

1. Type two or more characters in **Find host, VM, datastore, volume…**. You can mix words for name, type, center or service. Click a match, or move with **↑** and **↓** and press **Enter**; opening a match empties the box. **Esc** hides the matches but keeps your text. To clear the search, delete the text.
2. To look at one center, open **More > Center** and pick it, or pick **No center (unmatched names)**. This narrows the search, gauges, lists, **Needs attention** and **Right-sizing** to that center. The headline still covers all centers.
3. Click **Show** to open a group of problems and **Close** to fold it. Click the title of the volume warning group to list those warnings on **NetApp**.
4. To see everything again, click **×** on **Filter** or choose **More > All centers**. The filters on each list stay as they are, so check them one by one.

### Filter the NetApp list

<!-- figure:vi_sop_filter -->

1. Under **NetApp > Aggregates and volumes**, type in **Search volume, SVM, aggregate, datastore**. Cluster names work too.
2. Narrow the list with **All centers**, **All aggregates** or **All SVMs**. When you change the center here, the aggregate and SVM choices go back to all.
3. Change **Any state** to **At or over a limit**, **Critical**, **Warning**, **OK**, **Not read**, **Pinned** or **Ignored (grey)**. Each state chip turns its filter on or off. **Hidden** opens the list of exclusions.
4. **Clear filters** resets the list. **At or over a limit** shows the first ten volumes. Click **Show** to see the rest and **Show only the first 10 volumes** to fold them again.

### Group the VMware list

1. Open **More > Group by …**. Choose **Cluster**, **Name** (ignores numbers at the end of names), **Word rules** or **Words + own** (shared groups first).
2. Set **Order** to **Worst first** or **Settings order**. To go back to the normal sections, choose **Center (default)** or click **Hide bar**. This browser remembers your grouping and order.
3. Click **Fold** or **Open** on a group to close or open it. Under **Edit groups…**, use **Try a name** to test which word rule a name falls under.
4. To make a shared group, portal admins choose a grouping, click **Select to group**, tick hosts or datastores, enter a **New group name** and click **New group…**.
5. Under **Edit groups…**, admins can **Rename** a shared group, or **Delete** it after they confirm. Its members then go back to the word rules.

### Filter Right-sizing

1. Narrow the list with **Cluster**, **History** or **Confidence**, or type a **VM or service**. In **Lanes**, click a cluster bar to filter by that cluster, and click it again to release it. Switching lanes resets those three menus but keeps your search text.
2. In **Map** and **Table**, **Verdict** is set to **To change** (too big, too small or limited). Switch it to **All verdicts** to see every VM. On the map, drag around dots to filter to those VMs, and click **×** on **Picked on map** to release them.
3. **Clear** puts all filters back to their defaults, including **To change**. In **Lanes** or **Map**, **Order** is separate: set it back to **Most freed first** yourself.

### Check the other lists

1. In **Hidden and ignored > Objects**, pick **Hidden**, **Ignored**, **Critical** or **Ends soon** (ends today or in the next seven days). **All** shows the whole list again. Click a name for its details, or **Rule** to see the rule that covers it.
2. In **Sources**, pick **vCenters**, **NetApp** or **Needs you** (sources with problems). Click **All** to see every source again.

## 4. How to follow the storage chain both ways

### From an aggregate to hosts and VMs

1. With the guide on, **Overview > How the parts hang together, live** shows boxes that open lists and badges that open problems.
2. Under **NetApp > Aggregates and volumes**, click the count on an aggregate row to unfold its volumes. When no filter is set, volumes over a limit are also listed on their own above.
3. Click the aggregate name. Under **Volumes in it** (fullest first), read **Datastore** for each volume. Open a volume to see every name linked to it.
4. In **Where it sits**, click a datastore box to open it. Up to three datastores are shown; use the search to find the others. **no datastore** means no link to a datastore is known.
5. Check **Mounted on** to see how many hosts use the datastore, and **VMs on it** to see its VMs with their services and hosts.

### From a datastore to the aggregate

1. In **VMware > Datastores**, expand **show them** or **show it** if the rows are folded, and read **Volume / aggregate**. Click the datastore name to open it; the name is also a link under **Datastores by group**.
2. **Backed by** names the volume, pool and cluster. In **Where it sits**, open the volume for its **SVM** and **snap reserve**, then the aggregate for its free space and **Expand limit**.
3. If you see **no volume match**, **Not verified**, **no volume read** or **not read**, check **Sources** and **Hidden and ignored**. A hidden or ignored volume or pool can break these links.

### Find one VM's storage

1. Pick a **VM** result in the search. Its host opens with the VM highlighted. **Where** shows its cluster and vCenter.
2. Open the datastores listed under **Datastores it mounts**. On each one, check that the VM is listed under **VMs on it**; use **Show** to see more. A VM can use more than one datastore.
3. From each datastore, follow **Backed by** and **Where it sits** as described above.

## 5. How to read a problem and decide

<!-- figure:vi_sop_problem -->

1. Open **Details** and read **Next step** and **What it hits**. For a full datastore, volume or aggregate, check how many VMs, which hosts and which domain controllers are hit. Service chips show priority: **P1** (essential), **P2** (important), then **P3** (lower priority). One VM can serve several services.
2. If VM names are listed, follow **Where it sits** to each datastore (chapter 4). Check the related warnings, and expand **raw alerts behind this row** to see the evidence and how old it is.
3. Read **What this means**, **Check first** and **Then** before you decide. Use **Back** or **Esc** to leave the details.

### Before taking a host down

1. Click **Room for a failure**. Under **Clusters and hosts**, open the cluster. **N+1** checks whether the cluster still has enough capacity after one host fails. Stop if you see **Lost**, a lone host or **Not read**.
2. Check **Hosts** for hosts that are down or in maintenance. Under **Load, cluster average**, hover over the **CPU** and **Memory** bars to see the limits.
3. Click the host and check **State**, **Problems on it** and **VMs on it**.

### Run a host action

1. From a host problem, click the host in **Where it sits** to open it. If the header shows **Read-only**, host actions are turned off or you do not have **Run**. Each job also needs **Run** on its own template.
2. For VMware, click **Maintenance mode** and set **Action** to **Start maintenance mode** or **Exit maintenance mode**.
3. For SolarWinds, click **Unmanage / Re-manage**. **Unmanage in SolarWinds** pauses alerts; set **Duration** to **1h**, **4h**, **8h** or **until**. **Re-manage in SolarWinds** turns monitoring back on and ignores the duration.
4. Enter a **Reason / ticket**, then check the host and the action. **Cancel** closes the form. **Run action** asks AAP to start a live job right away, without a workflow approval.
5. With the job templates as the set-up job makes them, nothing starts: the form shows an error line ending "must accept extra_vars (hosts, action, duration, reason, dry_run) at launch." Then run the job in AAP itself: "SolarWinds - unmanage / re-manage hosts" or "VMware - host maintenance mode". If a template does accept these fields but is set to ask once more before launch, the line reads "Confirm launch of …?". This form cannot answer it, so **Run action** only asks again; run that job in AAP too.
6. If **Launched** appears, write down the AAP job number. **Open job** may show **Not here** even though the job started; then look the job up in AAP by its number. After the next refresh, check the host again.

### Ask ACT

1. In the details of a problem or item, click **Ask ACT about this**. Read the question that is filled in for you; if you edit it, the link to the item is dropped. Open **What is sent** to see what goes with the question.
2. Send it with **Send** or **Enter**, or click one of the suggestions. **Shift+Enter** starts a new line. **Stop** asks ACT to cancel the question that is running.
3. Under **Questions**, click an earlier question to go back to it. To see saved answers, open **Conversation history** and expand a question; choose **Back to chat** to return.
4. **Follow-ups use** shows what the next question builds on. **Start over** clears this conversation so you can begin a new topic.

### Work with an answer

1. Click a heading to sort. **Show more** shows more results. Click **×** on a filter to remove it; the question then runs again without it.
2. **Copy** copies the answer text and rows. **Download CSV** saves the results as a file. **Show these on VI & NetApp** marks the matching rows on the page, and **Clear** removes the marks.
3. Rate the answer with **Helpful** or **Not helpful**.
4. On a job card, use **Last report** or **Fill in the Run form** when they are offered. ACT never starts a job itself. If you are missing access, click **Ask for access**, then **Send request**.

### Move or resize Ask ACT

1. On wide screens, drag the header to move the window, drag the bottom right corner to resize it, or drag the divider to make **Questions** wider.
2. **Tab** and **Shift+Tab** move between the controls inside the window only. To move or resize with the keyboard, focus a grip and use the arrow keys. **Reset window** puts the layout back. **Esc** closes the window, and **Alt+A** opens or closes Ask ACT.

### Send feedback

1. Choose **Feedback** in the header to rate the page, or in **Details** to rate one problem. Pick **Useful**, **Wrong** or **Noisy**.
2. Add a note if you want, then click **Send** (page) or **Send feedback** (problem). **Operations feedback** keeps your account name with your comment.
3. Admins can open the log with **Open the feedback log** or **More > Feedback log**. They set **Rating** and **Item**, click **Filter**, then **Download CSV** to save it.

Access is given in **Admin > Access**: **Pin**, **Hide** and **Sources** for **VI & NetApp**, **Run** for jobs, and **Admin** for the feedback log.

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

E-mail reports still list these objects. A gauge can stay red after you acknowledge its problem. Hiding or ignoring a host also covers its load, certificate and SolarWinds findings. Hiding or ignoring a snapshot finding leaves its volume in view.

### Mark work underway

<!-- figure:vi_sop_attention -->

1. In **Needs attention**, click **Acknowledge** on a row or a group. To pick only some problems in a group, click **Show**, tick them, then click **Acknowledge ticked** (up to 100 at a time). Rows marked **Always shown** can only be acknowledged, not hidden.
2. Type a note of up to 60 characters if you want, then click **Save** or press **Enter**. **Esc** cancels. **Being worked** then shows who acknowledged the problem, when, and the note.

### Hide or ignore items

<!-- figure:vi_sop_hide -->

1. Click **Hide** on a row or group, then **Hide or ignore this one** if it is offered. **Hide ticked** works on the members you ticked. Protected findings always stay open.
2. For storage, use **Hide** on a row, **Hide or ignore** in the details, or **Hide or ignore** on ticked **NetApp** rows. Volume details list **LUNs on it**; expand the count of hidden LUNs to see them.
3. **Hide** on an aggregate normally hides its volumes too. **Ignore** on an aggregate leaves its volumes counted. LUNs follow their volume's choice unless a choice is set on the LUN itself.
4. Pick a **Why**; if you pick **Other**, you must add a note. Under **Until**, choose a period, choose **Pick a date** and set an **End date**, or choose **No end date**. A broken-off copy must get an end date within 30 days.
5. Leave **Bring it back if it turns critical** switched on. Click **Save for the team**. For a pinned item, choose **Ignore**, or choose **Unpin and hide** and then **Confirm: unpin then hide** (this also needs **Pin**).

### Cover future matches

1. Open the hidden count, or **Nothing hidden**, and choose **Rules > + Add a rule**. You can also start from **Hide all N like this** or **Make these N a rule**.
2. Pick a scope, for example an SVM or a name prefix. Check the preview of matches, set the choices and click **Save the rule for the team**. A choice made on the item itself wins over any rule; otherwise the first matching rule applies.

### When things come back into view

| What happens | What the page does | What you see |
|---|---|---|
| **Undo** in **Being worked** | Reopens one problem | It is open again |
| **Undo all** in **Being worked** | Reopens a group | The group is open again |
| An acknowledged problem gets worse: priority rises, use climbs at least two percentage points or the group grows | Ends the acknowledgement | The row says why; **History** shows **Acknowledgement ended: got worse** |
| Every read behind it confirms the problem is gone | Ends the acknowledgement | **History** shows **Acknowledgement ended: problem gone**; a recurrence starts open |
| A hidden or ignored item recovers | Keeps the exclusion | No change |
| An end date passes (it ends the day after) | Removes the entry or rule | **History** shows **End date passed**; another exclusion may still cover the item |
| A hidden item with **Bring it back if it turns critical** turns critical | Counts it again | **Back: critical**; after recovery it is excluded again |
| Readings are missing | Cannot confirm recovery | No change |
| A critical problem saved with **Bring it back if it gets worse** gets worse as above, or a different critical finding appears | Brings it back | It is visible again |

### Check exceptions and restore items

1. The header and **TV view** flag critical items still kept out of sight. To bring back a rule's critical matches, under **Rules** switch **Stays if critical** to **Back if critical**.
2. Host outages, stale or unknown items, and broken-off copies without a valid short end date always stay in view. If saved choices cannot be read, **Hide list unavailable** shows and the list counts as empty.
3. To take back a save, click **Undo** within six seconds. Later, use **Objects > Bring back** for one entry or for several ticked entries.
4. To change an entry, use **Objects > Change**, or **Rules > Edit** for a rule. Change **Until**, or switch to **Ignore** to show the row again in grey, then click **Save changes**.
5. **Remove rule** releases the items it covered. If an item is renamed, a name prefix rule may stop matching it. Rules skip items marked **Pinned, kept** until they are unpinned.
6. Choose **Bring back only this one** for an item excluded through its aggregate or volume, or **Not this one** for an item a rule covers. The item then gets an **Exception** and stays visible. **Bring back** on the exception removes it.

### Check who changed what

1. Open **Hidden and ignored > History**. It lists changes newest first. Find the item to see who changed what, and when; **automatic** marks changes the system made.
2. **Show more** loads older changes, up to 90 days or 10,000 rows, whichever comes first.

## 7. Where to expand a volume and clean up snapshots

### Tell snapshots apart

1. If **Old VM snapshots** appears under **Needs attention**, check the age and size. VM snapshots live on datastores. Use the **VM - snapshot report** for the details.
2. NetApp snapshots live inside volumes. Once they use more than 100% of the **snap reserve**, they take up data space. The **NetApp snapshots page** link below **Replication** lists NetApp snapshots.
3. Aggregate details also offer general cleanup and expand links. On a problem, check that each link points at the right target.

### Expand a volume

1. Check the pool's free space and its **Expand limit**. Open the volume or its matched datastore and click **Expand: run NetApp - expand volume**. The link opens the job for that volume only when you have **Run**, the data is fresh, the aggregate is not blocked and exactly one job choice matches.
2. In **Actions > Confirm**, check the volume and size. Leave **Job type** at **Check - the plan only, nothing is changed** and click **Run**.
3. Read the plan. To apply it, open the form again, choose **Run - the job does its work** if it is offered, check the values and click **Run**. There is no workflow approval.
4. Follow the job status. When it is done, refresh and check the volume size, the pool's free space and the datastore's capacity.

### Clean up NetApp snapshots

1. If you have access to that page, click **NetApp snapshots** in the volume or matched datastore details. It opens filtered to that cluster and volume.
2. Tick the snapshots you may delete. Check the SVM, volume, names and age, and leave protected copies alone. When you pick several on one volume, **Exact total** estimates the space you get back, if you are allowed to use it.
3. **Delete selected** needs **Run** on the delete job. Check the list and confirm, twice if asked. The job checks retention and ownership itself.
4. Check which snapshots were deleted, skipped or failed, and **Space freed**. Then check the volume's free space and **snap reserve** again.

## 8. Right-sizing

1. This tab compares each VM's CPU and memory with its use, from the saved **VM - right-sizing report**. Hidden VMs are left out. Ignored VMs are not counted in the totals. Nothing here resizes a VM.
2. Open a row to see its limits, source and number of days. Aria Operations fills in days the vCenter collector missed. **History** tells **Collector + Aria**, **vCenter averages** and **No history** apart.
3. Choose **View > Lanes**. Expand **How it decides** to read why each VM is in its lane.

| Lane | Meaning | Next step |
|---|---|---|
| **Give back** | More resources than needed | Review proposed cuts |
| **Add** | Repeated busy days | Check cluster room |
| **Check first** | Limit, CPU wait or memory concern | Read the reason and check host or guest |
| **Held by Aria** | Aria days lack CPU ready, ballooning and swap | Defer cuts |
| **Waiting for history** | Too few days | Wait for more readings |
| **No action** | About right | Leave unchanged |

### Compare and refresh

1. Hover over a dot on the **Map** to see its CPU and active memory p95. Click the dot to clear the filters and jump to that VM. **Enter** or **Space** opens the dot or row that has focus.
2. In **Table**, click a heading with an arrow to sort, and a cluster name to fold that cluster. Use **Show** for more rows. **Check host** opens the host on VMware when it is offered.
3. Use **Copy ticket text** for one VM. For several VMs, tick their rows (ticks stay when you change filters) and click **Copy as ticket text**. **Untick all** clears the ticks. If copying fails, use **Copy ticket text manually**.
4. **Stale** means the results are more than 36 hours old. To update them, run the full **VM - right-sizing report** with a **Report database** credential. A limited run, or VMs without an identifier, keep the earlier results. **Refresh** or **Check again** reads the database again.

## 9. Pins

1. If you have **Pin** access, click **Pin** on a datastore, aggregate or volume. It joins the team watch list. Click **Pinned** to remove it again.
2. On **NetApp**, tick rows or the checkbox at the top of a column. **Pin** adds the picks that are not pinned yet. **Unpin** appears when all picks are pinned. **Clear ticks** clears the selection.
3. Under **Overview > Pinned**, expand **more pins** to see the rest. To change the order, choose **Arrange**, drag the pins or use the arrow keys, then click **Done**.
4. Open a pin marked **Not found**: the source was read but the item was not in it. It may have moved, been renamed or been removed. Check when it was last seen, and **Unpin** it if it is gone. **Undo** puts it back for six seconds.

## 10. Sources

<!-- figure:vi_sop_sources -->

1. Open **Sources > Details** to see each source's last read and origin. Entries from **Settings** are locked. **Not in e-mail reports** marks sources that are only read live. **Open on the VMware tab** or **Open on the NetApp tab** shows that source's inventory.
2. Changes need **Sources**. For entries added in the portal, **Test again** recopies the AAP login and tests it. **Remove…**, once you confirm it, stops the reads but keeps the login.
3. Click **+ Add a vCenter or NetApp**. Pick **vCenter** or **NetApp cluster**, enter the **Host name** and choose a **Login**. **Read again** reloads the list of logins.
4. **Test** saves a **New login** in AAP. When the test passes, **Add** becomes available; it tests once more, then saves and starts the reads.

## 11. Wall screen, sharing, reports and Help

### Copy a link

1. Open a tab, jump from **Centers** or open details, then copy the address from the browser. **TV view** has its own address too. From **Overview**, you can link to **Help** or to any **Hidden and ignored** tab.
2. For **NetApp**, copy the address of **Filter results** before you open any details. A `#netapp/list/` address keeps the search, picks and warning filters.
3. Links do not carry the top search, center changes, grouping, **Sources** or **Right-sizing** filters. Each browser remembers its own **View**. A `?q=` or `?site=` already in the address can apply again.

### Hand over a shift

1. Use the **Acknowledge** note to tell the next shift what to check. Expand **show them** to see more **Being worked** notes. Look over **Pinned** and **History**.
2. Choose **More > Share to Teams** to share the summary, or **Share to Teams** in details to share one item.
3. Check the preview and click **Share to Teams** again. Then paste in Teams with **Ctrl+V**. If that does not work, use **Save picture** or **Select text**.

### Display or look up details

1. **TV view** shows the gauges, problems, center lights and up to eight pins. With more pins than that, the worst come first and ignored ones last; ties keep the team order. **Exit TV view** takes you back.
2. **VMware reports** and **NetApp reports** open their areas under **Reports**.
3. In **Help > How to read this page**, open **SOP: how to use this page** or **SOP as a PDF**. **Docs: Operations** in the **More** menu opens Docs.
4. Click **Guide off** to turn the explanations on, then click a dotted word to see what it means. **Guide on** or **Hide guide** turns them off again.

## 12. When data looks old or shows Not read

1. **oldest** gives the age of the oldest feed. Hover over **feeds not read** to see the age and the reason, and click it to open **Sources**. Treat anything not read as unknown.
2. **Refresh failed** keeps the earlier numbers on screen. Click **Retry now** or **More > Refresh now**, then check the time again.
3. **Pause auto-refresh** stops the updates and shows **paused**. **Resume auto-refresh** starts the 45-second updates again. **held** means a form or ticks in **Needs attention** are holding updates back; after five minutes the page drops them.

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
