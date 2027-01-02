# SOP: monitoring VMware and NetApp

Open **Operations** > **VI & NetApp**.

## 1. The page at a glance

<!-- figure:vi_sop_overview -->

| Part | What it shows | What a click does |
|---|---|---|
| **Overview** | Health and problems | Opens the daily view |
| **VMware** | Compute and storage | Lists hosts and datastores |
| **NetApp** | Storage and copies | Lists pools, volumes and copies |
| **Right-sizing** | VM recommendations | Opens the last report results |
| Right now | Verdict line | Read only |
| Gauges | Gauge strip with limits | Opens an item or tab |
| **Needs attention** | Problems, worst first | Click a row for details |
| Volume warnings | Volumes at or above warning limits | Click the title to filter **NetApp** |
| **Pinned** | Team watch list | Opens details |
| Centers | Center cards | **VMware** jumps to a section. **NetApp** filters storage for a named center. |
| **How the parts hang together, live** | Layers by center | Opens lists or problems |
| **Where the old controls went** | Moved tools | Expands the list |
| Feed line | Age and gaps | Click **N of N feeds not read** to open **Sources**, then **Needs you N** |
| **Find host, VM, datastore, volume…** | Matches | Opens details |
| **Guide on** / **Guide off** | Current setting | Toggles explanations |
| **Help** | Page summary | Opens SOP links |
| **Sources** | Live systems | Opens read status |
| **Hidden and ignored** | Team exclusions, rules and history | Click **Nothing hidden**, **N hidden** or **N hidden · N ignored** |
| **Hide** | Row control | Opens choices |
| **TV view** | Wall display | Opens wall view |
| **More** | Page tools | Opens menu |
| **Reports** | Available reports | Click a report link to open its area |

### Find your task

| Task | Chapter |
|---|---|
| Check gauges, fleet, events or copies | 2 |
| Check VM history | 2 |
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

1. Open **Overview**. If **Filter** is shown, click **×** (**Show all centers**). Check feed ages (chapter 12).
2. Read the verdict line. **Action needed** means critical problems. **Watch** means warnings. **Not fully read** means missing readings. Scan the gauge strip, center cards, **Pinned** and the hidden critical count.
3. Start with the first critical row in **Needs attention**. Check its impact and review **Being worked** before acknowledging it.
4. Expand **N other warnings to plan this week** and **N housekeeping items** if folded. Recheck after refresh.

### Read a gauge

1. On percentage gauges, compare the reading with the outer band. Amber starts at the warning limit and red at the critical limit. Live gauges use portal settings or defaults. Aggregate readings from reports use that run's limits.
2. Read the caption for grey readings, including missing data and maintenance. Click a gauge to open the item or tab. If only a tab opens, check **Clusters and hosts**, **Nodes and disks** or **Replication** for the problem.

### Check the fleet weekly

1. Under **VMware** > **Fleet checks**, note the common build in **ESXi builds**. Expand folded host rows. Look for **differs** under **Build**. On narrow screens, open the host to check **Build**.
2. Check the days left under **Certificate**. Click that line to see the vCenter **Version**, **Services** and **Clusters**.
3. Scan the counts for **Orphaned VMs**, **Host alarms in vCenter**, **Unmanaged in SolarWinds** and **Planned maintenance**.
4. Review **Ends soon N** (chapter 3) and **Right-sizing** (chapter 8).

### Check VM history

1. Under **VMware**, read **From history (7 d)**. Click a count or **VMs from history** for the list. **History updates once a night**.
2. Pick **7 d** or **30 d** and a chip such as **Busy CPU** or **Gaps**. **Days over** counts the days on which any limit was met. Hidden and ignored VMs stay out.
3. Click a VM. **Overview** shows stored days, the right-sizing result and **Daily numbers**. **Over time** charts CPU, memory, CPU ready and taken-back memory for up to **100 d**, with limits, gaps, restarts and size changes.

### Check space, speed and recent events on NetApp

1. **Days to full** assumes current growth. Hover for daily growth. A dash means no estimate. Open a datastore or volume to compare growth with free space.
2. Compare **Latency** (in milliseconds) with its warning and critical limits. When the page shows them, also check the volume's **IOPS** and **MB/s**.
3. Under **EMS alerts, last N h**, check unread clusters, event times, nodes and repeats. Expand **ONTAP message** when offered. Text may stop at 400 characters.
4. Open a node under **Nodes and disks**. Check **takeover**, spares, rebuilds and alerts. Follow pool names under **Aggregates**.
5. Under **ONTAP versions**, **DRIFT** marks a cluster whose version differs from the most common one.

### Check SnapMirror

1. Under **NetApp** > **Replication**, read **lag vs limit**. **Lagging** means lag reached a threshold or exceeds twice the schedule interval. **Broken off** means updates stopped. Click **N copies on time - show them** or **1 copy on time - show it**.
2. Click the destination under **Copy (route)**. Check **From**, **To** and **State**. In problem details, look under **The copy** for **Why** when shown.
3. **SnapMirror page** opens the separate copy monitoring page.

## 3. How to find and filter

### Find an item or narrow the page

1. Type at least two characters in **Find host, VM, datastore, volume…**. Combine words for name, type, center or service. Click a match or use the up and down arrows and press Enter. Opening a match clears the box. Esc hides matches but keeps the text. Delete the text to clear it. Search checks the center after picking up to 12 matches. Type more of the name if needed.
2. Under **More** > **Center**, choose a center or **No center (unmatched names)**. This narrows search, gauges, inventory, **Needs attention** and **Right-sizing**. The verdict, **Fleet checks**, **EMS alerts, last N h** and **Latency** still cover the fleet. So do the counts on the first three tabs. **Replication** includes copies to or from the center.
3. Click **Show N** on a problem group or **N volumes** on an aggregate problem. Click **Close** to fold either list. The volume warning group's title opens those warnings on **NetApp**.
4. Click **×** (**Show all centers**) beside **Filter** or choose **More** > **All centers**. This keeps list filters except **Cluster** on **Right-sizing**, which resets to **All clusters**.

### Filter the NetApp list

<!-- figure:vi_sop_filter -->

1. Under **NetApp** > **Aggregates and volumes**, type in **Search volume, SVM, aggregate, datastore**. Cluster names work too.
2. Narrow the list with **All centers**, **All aggregates** or **All SVMs**. When you change the center here, the aggregate and SVM choices go back to all.
3. Change **Any state** to **At or over a limit**, **Critical**, **Warning**, **OK**, **Not read**, **Pinned** or **Ignored (grey)**. State chips toggle filters. **Hidden N** opens exclusions.
4. Choosing **At or over a limit** groups matches under **Filter results**. Click **Clear filters** to see the separate **At or over a limit** section. It starts with up to ten volumes. Click **Show N more volumes** to expand it. Click **Show only the first 10 volumes** to fold it again.

### Group the VMware list

1. Open **More** > **Group by …**. Choose **Cluster**, **Name** (ignores trailing numbers), **Word rules** or **Words + own** (shared groups first).
2. Set **Order** to **Worst first** or **Settings order**. To go back to the normal sections, choose **Center (default)** or click **Hide bar**. This browser remembers your grouping and order.
3. Click **Fold** or **Open** on a group to close or open it. Under **Edit groups…**, use **Try a name** to test which word rule a name falls under.
4. Under **Edit groups…**, portal admins can **Rename** a shared group or click **Delete** and confirm. After deletion, members return to the word rules.
5. **Select to group** offers no rows to tick. You cannot create a shared group here. Click **Done** to exit.

### Filter Right-sizing

1. Filter by **Cluster**, **History** or **Confidence**, or type a VM or service in **Find**. In **Lanes**, click a cluster bar to filter by cluster. Click again to clear it. Switching lanes resets those menus but keeps your search.
2. In **Map** and **Table**, **Verdict** defaults to **To change** (too big, too small or limited). **All verdicts** keeps other filters and excludes ignored VMs. Drag around dots to select VMs and switch to **All verdicts**. Click **Picked on map: N VMs ×** to restore the previous cluster and verdict.
3. **Clear** resets filters and restores **To change**. **Order** appears in **Map** but sorts only **Lanes**. Reset it separately to **Most freed first**.

### Check the other lists

1. In **Hidden and ignored** > **Objects**, choose **Hidden N**, **Ignored N**, **Critical N**, **Ends soon N** (today through seven days ahead) or **All N**. With **Hide** access, click **Rule** to see a matching rule. Click a name for details. A VM opens its problem or host. If neither matches, only **VMware** opens: the VM is not in the current host lists, so the top search does not find it either.
2. In **Sources**, pick **vCenters N**, **NetApp N**, **Needs you N** (problems) or **All N**.

## 4. How to follow the storage chain both ways

### From an aggregate to hosts and VMs

1. With the guide on, find **How the parts hang together, live** on **Overview**. Boxes open center lists and badges open problems. **Copies between centers** opens only **NetApp**. Find the destination under **Replication**.
2. Under **NetApp** > **Aggregates and volumes**, click an aggregate's volume count. Without filters, volumes at or over a limit appear separately above.
3. Click the aggregate name. Under **Volumes in it** (fullest first), open a volume. Its **Datastore** field lists all matching names.
4. **Where it sits** links up to three datastores. Click a box to open one. Search for the other names. **no datastore** means no known link.
5. Check **Mounted on** to see how many hosts use the datastore, and **VMs on it** to see its VMs with their services and hosts.

### From a datastore to the aggregate

1. Under **VMware** > **Datastores**, click **N datastores under N % - show them** or **N datastores OK - show them**. For one datastore the button ends in **- show it**. Read **Volume / aggregate** if visible. Click a datastore name here or under **Datastores by group**.
2. **Backed by** names the volume, pool and cluster. In **Where it sits**, open the volume for its **SVM** and **snap reserve**, then the aggregate for its free space and **Expand limit** when shown.
3. If you see **no volume match**, **Not verified**, **no volume read** or **not read**, check **Sources** and **Hidden and ignored**. A hidden or ignored volume or pool can break these links.

### Find one VM's storage

1. Pick a **VM** result in the search. Its host opens with the VM highlighted. **Where** shows its cluster and vCenter.
2. Open each datastore under **Datastores it mounts**. Check **VMs on it** for the VM. Click **Show N more VMs** if needed. A VM can use several datastores.
3. Read **Backed by** and follow the links in **Where it sits**.

## 5. How to read a problem and decide

<!-- figure:vi_sop_problem -->

1. If **Guide off** appears, click it first. Click a problem row or expand a group with **Show N** and click a member's name. Read **Next step** and **What it hits**. For a full datastore, volume or aggregate, check the VM count and affected domain controllers. Look for up to six host names, then **+N more**.
2. Up to eight service chips show priority from **P1** (essential) through **P2** (important) to **P3** (lower). A VM can serve several services. Check related warnings. Expand **N raw alerts behind this row** for evidence and age.
3. For storage problems, **Where it sits** links up to three datastores. Open each and check **VMs on it**. Use chapter 4 for the rest. For a host outage, look for **VMs that were on [host]**.
4. Read **What this means**, **Check first** and **Then** when shown. Use **Back** or Esc to return to the previous view.

### Before taking a host down

1. **Room for a failure** opens **VMware**. Find the cluster under **Clusters and hosts** and open it. **N+1** checks capacity after one host fails. Stop for **Lost**, **One host only, no spare** or **Not read**.
2. Check **Hosts** for hosts that are down or in maintenance. Under **Load, cluster average**, hover over the **CPU** and **Memory** bars to see the limits.
3. Click the host and check **State**, **Problems on it** and **VMs on it**.

### Run a host action

1. From a host problem, click the host under **Where it sits**. **Read-only** in the header means host actions are off or you lack **Run**. Each job needs **Run** on its template.
2. For VMware, click **Maintenance mode** and set **Action** to **Start maintenance mode** or **Exit maintenance mode**.
3. For SolarWinds, click **Unmanage / Re-manage**. **Unmanage in SolarWinds** pauses alerts. Enter `1h`, `4h`, `8h` or `until` in **Duration**. **Re-manage in SolarWinds** resumes monitoring and ignores duration.
4. Enter a **Reason / ticket**. Check host and action. **Cancel** closes the form. **Run action** requests immediate launch in AAP without workflow approval.
5. The default templates block launch. The error ends with “must accept extra_vars (hosts, action, duration, reason, dry_run) at launch.” A template accepting those fields may still ask “Confirm launch of …?” This form cannot confirm. **Run action** repeats the prompt. In either case run “SolarWinds - unmanage / re-manage hosts” or “VMware - host maintenance mode” in AAP.
6. After **Launched**, record the AAP job number. If **Open job** shows **Not here**, find that number in AAP. Recheck the host after refresh.

### Ask ACT

Ask “What is HA?” for an explanation or “How do I turn on HA?” for general steps. Check your version first. “Only in SITEA” still narrows your last live list.

1. Click **Ask ACT about this** in item details. Editing a problem question drops its link. Preview **What is sent**.
2. Pick a suggestion, click **Send** or press Enter. Shift+Enter adds a line. **■ Stop** requests cancellation.
3. Revisit **Questions** or expand a saved question under **Conversation history** (clock). Click **Back to chat**.
4. **Follow-ups use** shows the current topic. **Start over** clears the conversation.

### Work with an answer

1. Click a heading to sort. After ten rows, click **Show more (N more)** for the rest. Click **×** (**Remove filter: [label]**) to rerun without that filter.
2. **Copy** copies numbered steps or table rows. **Download CSV** saves results. **Show these on VI & NetApp** marks matching rows. **Clear** removes the marks.
3. Rate the answer with **Helpful** or **Not helpful**.
4. On a job card, use **Last report** (with the report time when known) or **Fill in the Run form** when offered. ACT never starts jobs. If needed, click **Ask for access**, then **Send request**.

### Move or resize Ask ACT

1. On wide screens, drag the header to move the window, drag the bottom right corner to resize it, or drag the divider to make **Questions** wider.
2. Tab and Shift+Tab move within the window. Focus a grip and use arrow keys to move or resize. **Reset window** restores the layout. Esc closes Ask ACT. Alt+A opens or closes it.

### Send feedback

1. Choose **Feedback** in the header for the page or in problem details for that problem. Pick **Useful**, **Wrong** or **Noisy**.
2. Add an optional note (500 characters maximum). Click **Send** (page) or **Send feedback** (problem). **Operations feedback** records your account name and comment.
3. Only portal admins can read the log. Click **Open the feedback log** or **More** > **Feedback log**. Set **Rating** and **Item**, click **Filter**, then **Download CSV**.

Under **Admin** > **Access**, admins can grant **Pin**, **Hide** and **Sources** for **VI & NetApp** and **Run** for jobs. They cannot grant portal admin access there.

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

E-mail reports still list these objects. Gauges can stay red after acknowledgement. Host exclusions cover load, certificates and SolarWinds. Snapshot exclusions leave volumes visible.

### Mark work underway

<!-- figure:vi_sop_attention -->

1. Under **Needs attention**, click **Acknowledge** for a row or group of up to 100. For larger groups or selected members, click **Show N**, tick up to 100 and click **Acknowledge ticked**. **Always shown** allows acknowledgement only.
2. Add a note of up to 60 characters if you like. Click **Save** or press Enter. Esc cancels. **Being worked** shows who acknowledged it, when and any note.

### Hide or ignore items

<!-- figure:vi_sop_hide -->

1. Click **Hide** on a row or group of up to 100. If prompted, choose **Hide or ignore this one** or **Hide or ignore these N**. For larger groups or selected members, click **Show N**, tick up to 100 and click **Hide ticked**. This skips protected findings.
2. Use **Hide** on storage rows or **Hide or ignore** in details. On **NetApp**, tick up to 100 rows and click **Hide or ignore N**. More ticks disable the button. In volume details, click **N hidden LUNs — show** under **LUNs on it**.
3. **Hide** on an aggregate normally hides its volumes too. **Ignore** on an aggregate leaves its volumes counted. LUNs follow their volume's choice unless a choice is set on the LUN itself.
4. Pick a reason under **Why**. **Other (short note)** requires 1–60 characters. For **Until**, choose a period, **No end date**, or **Pick a date** and set **End date**. Broken-off copies need an end date within 30 days.
5. Leave **Bring it back if it turns critical** on. Opened from **Needs attention**, a critical problem's switch reads **Bring it back if it gets worse**. Outside **Needs attention**, an item that is critical now stays on the page and counted while the switch is on: turn it off to quiet it now. For unpinned items, choose **Hide** or **Ignore**, then **Save for the team**. To keep a pin, choose **Ignore**, then **Save for the team**. To hide a pinned item, skip the save button. Click **Unpin and hide**, then **Confirm: unpin then hide**. This also requires **Pin**.

### Cover future matches

1. On **Overview**, click the hidden count or **Nothing hidden**, then **Rules** > **+ Add a rule**. Alternatively use **Hide all N like this** or **Make these N a rule**.
2. Choose a scope such as an SVM or a name prefix. Check the count and up to six sample names. Set the options and click **Save the rule for the team**. Direct choices override rules. Otherwise the first matching rule applies.

### When things come back into view

| What happens | What the page does | What you see |
|---|---|---|
| **Undo** in **Being worked** | Reopens one problem | It is open again |
| **Undo all** in **Being worked** | Reopens a group of up to 100 | Above 100 the button is disabled. Use **Undo** individually until 100 remain. |
| Priority rises, use climbs at least two percentage points or the group grows | Ends acknowledgement | The row explains why. **History** shows **Acknowledgement ended: got worse** |
| All contributing reads confirm recovery | Ends acknowledgement | **History** shows **Acknowledgement ended: problem gone**. A recurrence starts open |
| A hidden or ignored item recovers | Keeps the exclusion | No change |
| The day after the end date arrives | Removes entry or rule | **History** shows **End date passed**. Other exclusions may apply |
| A hidden or ignored item turns critical with **Bring it back if it turns critical** on | Counts it again | **Back: critical** until recovery, then excluded again |
| Readings are missing | Cannot confirm recovery | No change |
| With **Bring it back if it gets worse**, a critical problem worsens as above or another critical finding appears | Counts it again | Visible again |

### Check exceptions and restore items

1. The header and **TV view** flag excluded critical items. In **Rules**, switch **Stays if critical** to **Back if critical** to restore critical matches.
2. Host outages, stale or unknown items, and broken-off copies without a valid short end date always stay in view. If saved choices cannot be read, **Hide list unavailable** shows and the list counts as empty.
3. Click **Undo** within six seconds of saving. Later, in **Objects**, use **Bring back** for one direct entry. Tick up to 100 for **Bring back N**. More ticks disable the button.
4. Choose **Objects** > **Change** or **Rules** > **Edit**. Change **Until** or switch to **Ignore** for a grey row. Click **Save changes**.
5. **Remove rule** releases the items it covered. If an item is renamed, a name prefix rule may stop matching it. Rules skip items marked **Pinned, kept** until they are unpinned.
6. For an item covered by a rule, aggregate or volume, choose **Objects** > **Bring back only this one**. Each type shows eight items first. Expand the list in batches of up to 50. In **Rules**, **Not this one (N)** lists only the first 30 covered objects. Click **Not this one** beside a name. Either route keeps the item visible as an **Exception**. **Bring back** removes the exception.

### Check who changed what

1. Open **Hidden and ignored** > **History**. Find who changed what and when, newest first. **automatic** marks system changes.
2. **Show more (N older)** reveals up to 30 older changes at a time. History keeps 90 days or 10,000 rows, whichever comes first.

## 7. Where to expand a volume and clean up snapshots

### Tell snapshots apart

1. If **Old VM snapshots** appears under **Needs attention**, check the age and size. VM snapshots live on datastores. Use the VM - snapshot report for details.
2. NetApp snapshots live inside volumes. Once they use more than 100% of the **snap reserve**, they take up data space. The **NetApp snapshots page** link below **Replication** lists NetApp snapshots.
3. Aggregate details offer cleanup and **Expand**. Pick a volume or LUN. Check each problem link's target.

### Expand a volume

1. Check the pool's free space and its **Expand limit** when shown. Open the volume or datastore and click **Expand**. The form opens with it selected. Several LUNs: pick one, or use **Expand** on its row. **Expand not offered** gives the reason. Expanding needs **Run**.
2. In **Actions** > **Confirm**, check the volume and size. Leave **Job type** at **Check - the plan only, nothing is changed** and click **Run**.
3. Read the plan. To apply it, open the form again, choose **Run - the job does its work** if it is offered, check the values and click **Run**. There is no workflow approval.
4. Follow the job status. When it is done, refresh and check the volume size, the pool's free space and the datastore's capacity.

### Clean up NetApp snapshots

1. If you have access to that page, click **NetApp snapshots** in the volume or matched datastore details. It opens filtered to that cluster and volume.
2. Tick the snapshots you may delete. Check the SVM, volume, names and age, and leave protected copies alone. When you pick several on one volume, **Exact total** estimates the space you get back, if you are allowed to use it.
3. **Delete selected** needs **Run** on the delete job. Check the list and confirm, twice if asked. The job checks retention and ownership itself.
4. Check which snapshots were deleted, skipped or failed, and **Space freed**. Then check the volume's free space and **snap reserve** again.

## 8. Right-sizing

1. The saved **VM - right-sizing report** compares CPU and memory with use. Lists and totals exclude hidden and ignored VMs.
2. Open a row for limits, source and days. Click **Check host [name]** to open its host on **VMware**. **History** shows **Collector + Aria**, **vCenter averages** or **No history**.
3. Click **Lanes**. Expand **How it decides** to see how VMs enter each lane.

| Lane | Meaning | Next step |
|---|---|---|
| **Give back** | More resources than needed | Review proposed cuts |
| **Add** | Repeated busy days | Check cluster room |
| **Check first** | Limit, CPU wait or memory concern | Read the reason and check host or guest |
| **Held by Aria** | Aria days lack CPU ready, ballooning and swap | Defer cuts |
| **Waiting for history** | Too few days | Wait for more readings |
| **No action** | About right | Leave unchanged |

### Compare and refresh

1. Hover a **Map** dot for p95 values. Click to open the VM. Enter or Space opens a focused dot or row. **Show N more of N** (**Lanes**) and **Show N more** (**Map**) show 30 more rows.
2. In **Table**, sort with arrow headings or fold a cluster. **Show N more in [cluster]** expands past 12 rows.
3. Use **Copy ticket text** for one VM, or tick rows and click **Copy as ticket text**. **Untick all** clears ticks. If copying fails, use **Copy ticket text manually**.
4. **Stale** means over 36 hours old. Rerun the full **VM - right-sizing report** with **Report database** to update. **Refresh** or **Check again** rereads the database.

### Request a resize

1. Tick up to 10 VMs and click **Request resize ›**. **Not enabled**: switched off.
2. Adjust CPU or memory using pick lists; leave off extras. **Needs a shutdown** means that VM goes down and starts again.
3. Enter a reason, click **Check and request approval**.
4. Approval expires after 24 hours; changes run immediately after approval.
5. On changed VMs, click **Put the old size back ›**.

## 9. Pins

1. With **Pin** access, click **Pin** on a datastore, aggregate or volume. The team can share 40 pins. Click **Pinned** to remove one.
2. On **NetApp**, tick rows or the column checkbox. **Pin N to overview** adds new picks. **Unpin N** appears if all are pinned. **Clear ticks** clears picks.
3. On **Overview**, find **Pinned**. After eight pins, expand **N more pins**. Choose **Arrange**. Drag a pin or click ▲ (**Move up**) or ▼ (**Move down**). Click **Done**.
4. Open a pin marked **Not found**. The source was read but the item was missing. Check when it was last seen, if shown. It may have moved or changed name. If gone, click **Unpin**. Click **Undo** within six seconds to restore it.

## 10. Sources

<!-- figure:vi_sop_sources -->

1. In **Sources**, click **Details** for **Last read** and **Origin**. **Settings (locked)** entries are fixed. **Not in e-mail reports** means live only. **Open on the VMware tab** and **Open on the NetApp tab** open only the tab. Find the vCenter's **Certificate** line under **Fleet checks**. For NetApp, clear any center filter and search by cluster name under **Aggregates and volumes**.
2. Changes need **Sources** access. For portal entries, **Test again** recopies and tests the AAP login. Click **Remove…**, then **Remove [short host name]** to stop reads and keep the login.
3. Click **+ Add a vCenter or NetApp**. Pick **vCenter** or **NetApp cluster**, enter the **Host name** and choose a **Login**. **Read again** reloads the list of logins.
4. Click **Test**. AAP keeps a **New login** on success. On failure, the job tries to remove it. After a successful test, click **Add [short host name]** to retest, save and start reads.

## 11. Wall screen, sharing, reports and Help

### Copy a link

1. Open a tab, click a center light or open details, then copy the browser address. **TV view** has its own address. Use **Overview** to link to **Help** or a **Hidden and ignored** tab. These panels do not open from **Right-sizing**.
2. On **NetApp**, copy the address of **Filter results** before opening details. A `#netapp/list/` address keeps the search, menu choices and warning filters. It leaves out ticks.
3. Links do not carry the top search, center changes, grouping, **Sources** or **Right-sizing** filters. Each browser remembers its own sizing view. A `?q=` or `?site=` already in the address can apply again.

### Hand over a shift

1. Leave a handover note with **Acknowledge**. Expand **N more being worked — show them** after three entries. Check **Pinned** and the exclusion **History**.
2. Choose **More** > **Share to Teams** for the summary, or **Share to Teams** in details for one item.
3. Check the preview and click **Share to Teams** again. Then paste in Teams with Ctrl+V. If that does not work, use **Save picture** or **Select text**.

### Display or look up details

1. **TV view** shows gauges, problems, center lights and up to eight pins. With more pins, the worst come first and ignored ones last. Ties keep team order. **Exit TV view** returns to the page.
2. **VMware reports** and **NetApp reports** open their areas under **Reports**.
3. From **Overview**, click **Help**. Under **How to read this page**, open **SOP: how to use this page** or **SOP as a PDF**. **More** > **Docs: Operations** opens Docs.
4. Click **Guide off** to turn the explanations on, then click a dotted word to see what it means. **Guide on** or **Hide guide** turns them off again.

## 12. When data looks old or shows Not read

1. **oldest** gives the oldest feed's age. Hover over **N of N feeds not read** for ages and reasons. Click it to open **Sources** with its current filter. Choose **Needs you N**. Treat missing data as unknown.
2. **Refresh failed** leaves earlier numbers visible. Click **Retry now** or **More** > **Refresh now**. Recheck the time.
3. **held** means a form, menu or ticks in **Needs attention** delay updates. With auto-refresh on, the page clears them after five minutes without further interaction. **Pause auto-refresh** suspends the timer and shows **paused**. **Resume auto-refresh** restarts the timer and 45-second updates. A manual refresh clears held work immediately.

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
| 1.210.1 | 2027-01-02 | Unchanged | - |
| 1.210.0 | 2027-01-02 | Unchanged | - |
| 1.209.0 | 2027-01-01 | Unchanged | - |
| 1.208.1 | 2026-12-31 | Ask ACT explains terms and steps; Expand opens with the item selected; History help | 5, 7, 8 |
| 1.208.0 | 2026-12-31 | Request resize | 8 |
| 1.207.0 | 2026-12-31 | VM history | 1, 2 |
| 1.206.0 | 2026-12-31 | None | None |
| 1.205.3 | 2026-12-31 | None | None |
| 1.205.2 | 2026-12-31 | Help links to one SOP | 1–14 |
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
