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

1. Open **Overview**. Clear **Filter** with **×**. Check feed age (chapter 12).
2. Read **Right now**. **Action needed** means critical, **Watch** means warnings, **Not fully read** means gaps. Scan **Gauges**, **Centers**, **Pinned** and the hidden critical count.
3. Start with the first critical **Needs attention** row. Check impact and **Being worked** before acknowledging.
4. Expand **other warnings to plan this week** and **housekeeping**. Recheck after refresh.

### Read a gauge

1. Compare the percentage with the outer band. Amber starts at warning, red at critical. Live limits come from portal settings or defaults. Reported aggregates use report limits.
2. Grey can mean missing reads or maintenance. Read the caption. Click the gauge to open its item or tab.

### Check the fleet weekly

1. In **VMware > Fleet checks**, compare **ESXi builds** with the most common build. Follow the link when available to see differences.
2. Check days left under **Certificate**. Click the line for vCenter **Version**, **Services** and **Clusters**.
3. Scan the counts for **Orphaned VMs**, **Host alarms in vCenter**, **Unmanaged in SolarWinds** and **Planned maintenance**.
4. Review **Ends soon** and **Right-sizing**.

### Check space, speed and recent events on NetApp

1. Read **Days to full** as an estimate at current growth. Hover for the daily rate. A dash means no estimate. Open a datastore or volume to compare growth with free space.
2. Compare **Latency** in milliseconds with its warning and critical limits. Check the volume's **IOPS** and **MB/s** when shown.
3. Read **EMS alerts** for the hours shown. Check unread clusters, event time, node and repeats. Expand **ONTAP message** for the original wording.
4. Click a node under **Nodes and disks** for **takeover**, spares, rebuilds and alerts. Follow **Aggregates** to its pools.
5. Under **ONTAP versions**, **DRIFT** marks differences from the most common version.

### Check SnapMirror

1. In **NetApp > Replication**, compare **lag** with the limit. **Lagging** means lag reached a threshold or exceeded twice the schedule interval. **Broken off** means updates stopped. Expand **show it** or **show them** for healthy copies.
2. Click the destination under **Copy (route)**. Check **From**, **To** and **State**. For problems, check **The copy** for **Why** if shown.
3. **SnapMirror page** opens separate copy monitoring.

## 3. How to find and filter

### Find an item or narrow the page

1. Type two or more characters in **Find host, VM, datastore, volume…**. Combine name, type, center or service words. Pick a match or use **↑**, **↓** and **Enter**. Selection clears the box. **Esc** hides matches. Erase text to clear.
2. Under **More > Center**, pick a center or **No center (unmatched names)**. This narrows search, gauges, lists, **Needs attention** and **Right-sizing**. The headline covers all centers.
3. Use **Show** and **Close** to expand and fold problems. Click the volume warning group title to list those warnings on **NetApp**.
4. Click **×** on **Filter** or choose **More > All centers**. Check list filters separately.

### Filter the NetApp list

<!-- figure:vi_sop_filter -->

1. Under **NetApp > Aggregates and volumes**, type in **Search volume, SVM, aggregate, datastore**. Cluster names work too.
2. Narrow **All centers**, **All aggregates** or **All SVMs**. Changing center here resets aggregate and SVM.
3. Replace **Any state** with **At or over a limit**, **Critical**, **Warning**, **OK**, **Not read**, **Pinned** or **Ignored (grey)**. State chips toggle filters. **Hidden** opens exclusions.
4. **Clear filters** resets the list. **At or over a limit** shows ten volumes first. Expand with **Show**, fold with **Show only the first 10 volumes**.

### Group the VMware list

1. Open **More > Group by …**. Choose **Cluster**, **Name** (ignore trailing numbers), **Word rules** or **Words + own** (shared groups first).
2. Set **Order** to **Worst first** or **Settings order**. Restore **Center (default)** or click **Hide bar** for the normal sections. This browser remembers grouping and order.
3. Use **Fold** or **Open** on a group. Under **Edit groups…**, **Try a name** tests word rules.
4. Portal admins can choose a grouping, click **Select to group**, tick hosts or datastores, enter **New group name** and click **New group…**.
5. Under **Edit groups…**, admins can **Rename** a shared group or confirm **Delete** to return members to word rules.

### Filter Right-sizing

1. Choose **Cluster**, **History** or **Confidence**, or enter a **VM or service**. In **Lanes**, click a cluster bar to filter and again to release. Switching lanes resets those three menus but keeps search text.
2. In **Map** and **Table**, switch **Verdict** from **To change** (too big, too small or limited) to **All verdicts** for everything. Drag around dots to filter. **×** on **Picked on map** releases them.
3. **Clear** restores defaults including **To change**. In **Lanes** or **Map**, reset **Order** separately to **Most freed first**.

### Check the other lists

1. In **Hidden and ignored > Objects**, choose **Hidden**, **Ignored**, **Critical** or **Ends soon** (today through seven days ahead). **All** resets the list. Click a name for details or **Rule** for its rule.
2. In **Sources**, choose **vCenters**, **NetApp** or **Needs you** for problems. Return to **All**.

## 4. How to follow the storage chain both ways

### From an aggregate to hosts and VMs

1. With the guide on, **Overview > How the parts hang together, live** links boxes to lists and badges to problems.
2. Under **NetApp > Aggregates and volumes**, click the count to unfold volumes. Without filters, over-limit volumes appear separately above.
3. Click the aggregate name. Under **Volumes in it** (fullest first), check **Datastore**. Open a volume for all linked names.
4. In **Where it sits**, click a datastore box. Up to three appear. Search for others. **no datastore** means no known link.
5. Check **Mounted on** for host count and **VMs on it** for services and hosts.

### From a datastore to the aggregate

1. In **VMware > Datastores**, expand **show them** or **show it**. Read **Volume / aggregate**. Click the datastore name, also available under **Datastores by group**.
2. Check **Backed by** for volume, pool and cluster. In **Where it sits**, open the volume for **SVM** and **snap reserve**, then the aggregate for free space and **Expand limit**.
3. For **no volume match**, **Not verified**, **no volume read** or **not read**, check **Sources** and **Hidden and ignored**. Exclusions can break links.

### Find one VM's storage

1. Pick a **VM** search result. Its host opens with the VM highlighted. Read **Where** for cluster and vCenter.
2. Open candidates under **Datastores it mounts**. Confirm the VM under **VMs on it**. Use **Show** for more. A VM can use several datastores.
3. Follow **Backed by** and **Where it sits** as above.

## 5. How to read a problem and decide

<!-- figure:vi_sop_problem -->

1. Open **Details**. Read **Next step** and **What it hits**. For full storage, check VM counts, hosts and domain controllers. Service chips rank **P1** (essential), **P2** (important), then **P3** (lower priority). One VM can serve several services.
2. For VM names, follow **Where it sits** to each datastore (chapter 4). Check related warnings and expand **raw alerts behind this row** for evidence and age.
3. Read **What this means**, **Check first** and **Then** before deciding. Use **Back** or **Esc** to leave details.

### Before taking a host down

1. Click **Room for a failure**. Under **Clusters and hosts**, open the cluster. **N+1** checks capacity after one failure. Stop for **Lost**, a lone host or **Not read**.
2. Check **Hosts** for outages and maintenance. Under **Load, cluster average**, hover over **CPU** and **Memory** bars for limits.
3. Click the host. Check **State**, **Problems on it** and **VMs on it**.

### Run a host action

1. From a host problem, click the host in **Where it sits**. **Read-only** in the header means host actions are off or you lack **Run**. Each job also requires **Run**.
2. For VMware, click **Maintenance mode**. Set **Action** to **Start maintenance mode** or **Exit maintenance mode**.
3. For SolarWinds, click **Unmanage / Re-manage**. **Unmanage in SolarWinds** suspends alerts. Set **Duration** to **1h**, **4h**, **8h** or **until**. **Re-manage in SolarWinds** restores monitoring and ignores duration.
4. Enter **Reason / ticket**. Verify host and action. **Cancel** closes the form. **Run action** requests a live AAP job without workflow approval. The default templates reject these fields. A required second confirmation also blocks launch.
5. If **Launched** appears, record the AAP job number. **Open job** may show **Not here** even after launch. Recheck the host after refresh.

### Ask ACT

1. In problem or item details, click **Ask ACT about this**. Review the prefilled question. Editing drops the item link. Preview **What is sent**.
2. Submit with **Send** or **Enter**, or click a suggestion. **Shift+Enter** adds a line. **Stop** requests cancellation.
3. Under **Questions**, click an earlier question to revisit it. For saved answers open **Conversation history**, expand a question, then choose **Back to chat**.
4. Check **Follow-ups use** for context. **Start over** clears this conversation for a new topic.

### Work with an answer

1. Click headings to sort. **Show more** expands results. **×** removes a filter and reruns the question.
2. **Copy** copies answer text and rows. **Download CSV** saves results. **Show these on VI & NetApp** marks matching rows. **Clear** removes marks.
3. Rate the answer **Helpful** or **Not helpful**.
4. On a job card, use **Last report** or **Fill in the Run form** when offered. ACT never starts jobs. For missing access use **Ask for access**, then **Send request**.

### Move or resize Ask ACT

1. On wide screens, drag the header to move, bottom right corner to resize or divider to widen **Questions**.
2. **Tab** and **Shift+Tab** cycle inside the window. Focus a grip and use arrows. **Reset window** restores the layout. **Esc** closes it. **Alt+A** toggles Ask ACT.

### Send feedback

1. Choose **Feedback** in the header for the page or in **Details** for a problem. Pick **Useful**, **Wrong** or **Noisy**.
2. Add an optional note. Click **Send** (page) or **Send feedback** (problem). **Operations feedback** records your account and comment.
3. Admins can choose **Open the feedback log** or **More > Feedback log**. Set **Rating** and **Item**, click **Filter**, then **Download CSV**.

**Admin > Access** grants **Pin**, **Hide** and **Sources** for **VI & NetApp**, **Run** for jobs and **Admin** for the feedback log.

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

E-mail reports still list these objects. Gauges can stay red after acknowledgement. Host exclusions cover load, certificates and SolarWinds. Excluding a snapshot finding leaves its volume visible.

### Mark work underway

<!-- figure:vi_sop_attention -->

1. In **Needs attention**, click **Acknowledge** on a row or group. For selected problems, click **Show**, tick members, then **Acknowledge ticked**. Maximum 100. **Always shown** allows acknowledgement only.
2. Add up to 60 characters and click **Save** or press **Enter**. **Esc** cancels. **Being worked** shows who, when and the note.

### Hide or ignore items

<!-- figure:vi_sop_hide -->

1. Click **Hide** on a row or group, then **Hide or ignore this one** if offered. **Hide ticked** covers selected members. Protected findings stay open.
2. For storage, use **Hide** on a row or **Hide or ignore** in details or on ticked **NetApp** rows. Volume details list **LUNs on it**. Expand the hidden LUN count to inspect them.
3. **Hide** on an aggregate normally hides its volumes. **Ignore** leaves volumes counted. LUNs inherit volume choices unless overridden.
4. Pick **Why**. **Other** requires a note. Under **Until**, choose a period, **Pick a date** and **End date**, or **No end date**. Broken-off copies require expiry within 30 days.
5. Keep critical returns on. Click **Save for the team**. For pins choose **Ignore** or **Unpin and hide**, then **Confirm: unpin then hide** (also needs **Pin**).

### Cover future matches

1. Open the hidden count or **Nothing hidden**. Choose **Rules > + Add a rule**. Shortcuts include **Hide all N like this** and **Make these N a rule**.
2. Select a scope (SVM or name prefix, for example). Preview matches, set choices and click **Save the rule for the team**. Direct choices win, then the first matching rule.

### When things come back into view

1. In **Being worked**, **Undo** reopens one problem. **Undo all** reopens a group.
2. Acknowledgement ends if priority rises, usage climbs at least two percentage points or membership grows. The row explains why. **History** shows **Acknowledgement ended: got worse**.
3. Once all contributing reads confirm recovery, **History** shows **Acknowledgement ended: problem gone**. Recurrences start open. Exclusions survive recovery.
4. Entries and rules expire the day after their end date. **History** shows **End date passed**. Other exclusions can still apply.
5. **Bring it back if it turns critical** restores counting with **Back: critical**. Recovery resumes exclusion. Missing reads cannot confirm recovery.
6. For critical problems, **Bring it back if it gets worse** uses step 2's triggers. A different critical finding also restores visibility.

### Check exceptions and restore items

1. The header and **TV view** flag critical items still excluded. Under **Rules**, switch **Stays if critical** to **Back if critical**.
2. Host outages, stale or unknown items and broken-off copies without valid short end dates bypass exclusions. If saved choices cannot be read, **Hide list unavailable** signals an empty list.
3. Use **Undo** within six seconds of saving or **Objects > Bring back** for one or several ticked entries.
4. Use **Objects > Change** or **Rules > Edit**, adjust **Until** or switch to **Ignore** for grey rows, then **Save changes**.
5. **Remove rule** releases matches. Renaming can break prefix matches. Rules skip **Pinned, kept** until unpinned.
6. Choose **Bring back only this one** for inherited exclusions or **Not this one** for rules. **Exception** keeps the item visible. **Bring back** removes the exception.

### Check who changed what

1. Open **Hidden and ignored > History**. Find the item, newest first. Check who changed what and when. **automatic** marks system changes.
2. **Show more** reveals older changes, up to 90 days or 10,000 rows, whichever comes first.

## 7. Where to expand a volume and clean up snapshots

### Tell snapshots apart

1. If **Old VM snapshots** appears under **Needs attention**, check age and size. These copies live on datastores. Use **VM - snapshot report** for details.
2. NetApp snapshots live in volumes. Above 100% **snap reserve**, they consume data space. **NetApp snapshots page** below **Replication** lists NetApp snapshots.
3. Aggregate details also offer general cleanup and expansion links. Verify targets on problem links.

### Expand a volume

1. Check pool space and **Expand limit**. Open a volume or matched datastore. Click **Expand: run NetApp - expand volume**. Targeting requires **Run**, fresh data, an unblocked aggregate and one matching job choice.
2. In **Actions > Confirm**, verify volume and size. Keep **Job type** at **Check - the plan only, nothing is changed**. Click **Run**.
3. Review the plan. To apply, reopen, choose **Run - the job does its work** if offered, verify values and click **Run**. No workflow approval.
4. Check job status. Refresh and verify volume size, pool space and datastore capacity.

### Clean up NetApp snapshots

1. With page access, click **NetApp snapshots** in volume or matched datastore details to filter by cluster and volume.
2. Tick eligible snapshots. Verify SVM, volume, names and age. Skip protected copies. **Exact total** estimates reclaimable space for multiple picks on one volume when permitted.
3. **Delete selected** requires **Run** on the deletion job. Check the list and confirm twice if prompted. The job checks retention and ownership.
4. Check deleted, skipped and failed results and **Space freed**. Recheck volume free space and **snap reserve**.

## 8. Right-sizing

1. Compare assigned CPU and memory with usage from the saved **VM - right-sizing report**. Hidden VMs are omitted. Ignored VMs stay out of totals. Nothing here resizes a VM.
2. Open a row for limits, source and days. Aria Operations fills days missing from the vCenter collector. **History** also distinguishes **Collector + Aria**, **vCenter averages** and **No history**.
3. Choose **View > Lanes**. Expand **How it decides** for the reasons.

| Lane | Meaning | Next step |
|---|---|---|
| **Give back** | More resources than needed | Review proposed cuts |
| **Add** | Repeated busy days | Check cluster room |
| **Check first** | Limit, CPU wait or memory concern | Read the reason and check host or guest |
| **Held by Aria** | Aria days lack CPU ready, ballooning and swap | Defer cuts |
| **Waiting for history** | Too few days | Wait for more readings |
| **No action** | About right | Leave unchanged |

### Compare and refresh

1. Hover over a **Map** dot for CPU and active memory p95. Click to clear filters and reveal the VM. **Enter** or **Space** opens a focused dot or row.
2. In **Table**, click arrow headings to sort and cluster names to fold. Use **Show** for more rows. **Check host** opens VMware when offered.
3. Use **Copy ticket text** for one VM. For several, tick rows across filters and click **Copy as ticket text**. **Untick all** resets selection. If copying fails use **Copy ticket text manually**.
4. **Stale** means over 36 hours old. Run the full **VM - right-sizing report** with a **Report database** credential. Restricted runs or missing VM identifiers preserve previous results. **Refresh** or **Check again** rereads the database.

## 9. Pins

1. With **Pin** access, click **Pin** on a datastore, aggregate or volume. It joins the team watch list. Click **Pinned** again to remove it.
2. Tick **NetApp** rows or a column checkbox. **Pin** adds new picks. **Unpin** appears when all picks are pinned. **Clear ticks** cancels selection.
3. Under **Overview > Pinned**, expand **more pins**. Choose **Arrange**, drag or use arrows, then **Done**.
4. Open **Not found**. The source answered but the item may have moved, changed name or disappeared. Check last sighting, then **Unpin** obsolete entries. **Undo** reverses removal for six seconds.

## 10. Sources

<!-- figure:vi_sop_sources -->

1. Open **Sources > Details** for last read and origin. **Settings** entries are locked. **Not in e-mail reports** marks live-only sources. **Open on the VMware tab** or **Open on the NetApp tab** shows inventory.
2. Changes require **Sources**. For portal entries **Test again** recopies and tests the AAP login. Confirming **Remove…** stops reads but retains the login.
3. Click **+ Add a vCenter or NetApp**. Pick **vCenter** or **NetApp cluster**, enter **Host name** and choose **Login**. **Read again** refreshes logins.
4. **Test** stores a **New login** in AAP. A pass enables **Add**, which retests and starts reads.

## 11. Wall screen, sharing, reports and Help

### Copy a link

1. Choose a tab, jump from **Centers** or open details. Copy the browser address. **TV view** also has an address. From **Overview**, link to **Help** or any **Hidden and ignored** tab.
2. For **NetApp**, copy **Filter results** before opening details. `#netapp/list/` preserves search, picks and warning filters.
3. Links omit top search and center changes, grouping, **Sources** and **Right-sizing** filters. Each browser remembers its own **View**. Existing `?q=` or `?site=` can reapply.

### Hand over a shift

1. Use the **Acknowledge** note for the next check. Expand **show them** for additional **Being worked** notes. Review **Pinned** and **History**.
2. Choose **More > Share to Teams** for the summary or **Share to Teams** in details for one item.
3. Check the preview. Click **Share to Teams** again. Paste with **Ctrl+V** in Teams. If needed use **Save picture** or **Select text**.

### Display or look up details

1. **TV view** shows gauges, problems, center lights and up to eight pins. Overflow puts worst first, ignored last, ties in team order. **Exit TV view** returns.
2. **VMware reports** and **NetApp reports** open their **Reports** areas.
3. In **Help > How to read this page**, open **SOP: how to use this page** or **SOP as a PDF**. **Docs: Operations** under **More** opens Docs.
4. Click **Guide off** to enable explanations. Click dotted words for meanings. **Guide on** or **Hide guide** disables guidance.

## 12. When data looks old or shows Not read

1. Check **oldest** for feed age. Hover over **feeds not read** for age and reason. Click for **Sources**. Treat gaps as unknown.
2. **Refresh failed** leaves earlier numbers visible. Click **Retry now** or **More > Refresh now**. Recheck the time.
3. **Pause auto-refresh** shows **paused**. **Resume auto-refresh** restarts 45-second updates. **held** indicates a form or ticks in **Needs attention**. Automatic refresh drops them after five minutes.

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
