# SOP: monitoring VMware and NetApp

Open **Operations > VI & NetApp**. New here? Read **VI for beginners**.

## 1. The page at a glance

<!-- figure:vi_sop_overview -->

| Part | What it shows | What a click does |
|---|---|---|
| Overview | Headline, gauges, problems, pins, centers | Opens main view |
| VMware | Cluster, host, datastore, fleet counts | Lists clusters, hosts, datastores, **Fleet checks** |
| NetApp | Aggregate, volume, node, copy, alert counts | Lists storage, nodes, copies, alerts |
| Right now | Headline verdict, callout 6 | Read only |
| Gauges | Eight dials vs limits | Opens worst item or tab |
| Needs attention | Grouped causes, worst first, callout 7 | **Details**, **Acknowledge**, **Hide** |
| Volume warnings | Warning volumes over limit | **Show all** or **Show it** filters NetApp |
| Pinned | Shared team items, callout 8 | Opens item details |
| Centers | One health card per center | Opens center on tab |
| How the parts hang together, live | Live path from hosts to aggregates | Box opens list; badge opens problem |
| Where the old controls went | Moved tool locations | Expands list |
| Feed line | Age and unread count, callout 5 | Hover for ages; click unread for **Sources** |
| Find host, VM, datastore, volume | Matches in view, callout 1 | Opens item or VM host |
| Guide on / Guide off | Tooltips and step boxes, callout 2 | Turns guidance on or off |
| Help | One-screen summary, callout 2 | Opens guides and PDFs |
| Sources | Live vCenters and NetApp, callout 2 | Opens **Sources** panel |
| Hidden and ignored | Excluded counts, callout 5 | Opens objects, **Rules**, **History** |
| Hide | Exclude state on storage row | Opens **Hide or ignore** |
| TV view | Wall mode, up to eight pins, callout 2 | **Exit TV view** returns |
| More | Filter, refresh, group, share, log, callout 2 | Opens **More** menu |
| Reports | VMware and NetApp links, callout 3 | Opens **Reports** at that area |

## 2. How to check the page each day

1. Open **Operations > VI & NetApp** on **Overview**, callout 4, and read **Right now**. You see **All good**, **Watch**, **Action needed**, or **Not fully read**.
2. Check the feed line beside the tabs. If feeds are unread or old, see chapter 10 before trusting green items.
3. Look below the title for a **Filter** pill. Click **×** to check every center.
4. Scan **Gauges** and **Pinned**. Click anything not green to open it.
5. Work **Needs attention** top down. Open **Details** on every critical row first, then expand **other warnings to plan this week** and **housekeeping** items.
6. Check **Volume warnings**. Click **Show all** or **Show it** to open those volumes on **NetApp**.
7. Check **Centers** or **How the parts hang together, live** by site. Confirm planned work, then confirm recovery before closing tickets.
8. If something on the page is wrong or noisy, click **Feedback** in the page head, pick **Useful**, **Wrong** or **Noisy**, add a note and click **Send**.

### Once a week

1. On **VMware**, read **Fleet checks** for build drift, certs with 30 days or less left, orphaned VMs, host alarms, and unmanaged hosts.
2. On **NetApp**, review **ONTAP versions**, **EMS alerts**, **Latency**, and items showing 30 days or less in **Days to full**.
3. Check old VM snapshots and open **Hidden and ignored** to review **Ends soon**.

## 3. How to find one host, VM, datastore or volume

### Use the top Find box

1. Click **Find host, VM, datastore, volume…** in the top bar.
2. Type two or more characters of a name, type, center, or service. Add words to narrow matches.
3. Read the match list. It covers vCenters, clusters, hosts, VMs, datastores, aggregates, volumes, SnapMirror copies, nodes, and problems inside your center filter.
4. Use arrows and **Enter**, or click a match. A VM opens its host and highlights that VM; other items open their own panel. Press **Esc** to close.

### Filter the NetApp storage list

<!-- figure:vi_sop_filter -->

1. Open **NetApp** and go to **Aggregates and volumes**. **At or over a limit**, callout 4, shows ten fullest volumes; click **Show more volumes** or **Show only the first 10 volumes**.
2. Click an aggregate's volume count under **All aggregates** to show or hide its volumes.
3. Click a state chip, callout 2: **Critical**, **Warning**, **Not read**, **Pinned**, or **Ignored**. Click again to clear, or click **Hidden** to open **Hidden and ignored**.
4. Type in **Search volume, SVM, aggregate, datastore**, callout 3, or pick from **All centers**, **All aggregates**, **All SVMs**, and **Any state**. **Any state** adds **At or over a limit**, **OK**, and **Ignored (grey)**.
5. Click **Clear filters** to reset. Filters stay in the address bar for bookmarks or sharing.
6. From **Overview**, click **Show all** or **Show it** on **Volume warnings** to open **NetApp** pre-filtered.

## 4. How to filter to one center or group the VMware list

### Show only one center

1. Click **More** at top right.
2. Under **Center**, click a center name, or **No center (unmatched names)**. A notice confirms the change.
3. Check the **Filter** pill under the page title, callout 1 of the filter picture.
4. Every part narrows to that center: **Gauges**, **Needs attention**, **Volume warnings**, **Pinned**, **Centers**, **How the parts hang together, live**, **Find**, **VMware**, and **NetApp**.
5. Click **×** on the **Filter** pill, or **More > All centers**, to reset. If a center vanishes on refresh, a banner resets the view; click **Dismiss**.

### Group and order the VMware list

1. Click **More > Group by …**. **VMware** opens with the grouping toolbar.
2. Under **Group by**, pick **Center (default)**, **Cluster**, **Name**, **Word rules**, or **Words + own**. Items regroup into bands with worst-state counts.
3. Under **Order**, pick **Worst first** or **Settings order**. Tables always sort unreachable, down, or fullest rows first.
4. Click **Fold** or **Open** on any band. Click **Edit groups…** to view rules, test names in **Try a name**, and click **Close**.
5. Portal admins can click **Select to group**, tick rows, enter **New group name**, and click **New group…**. Use **Rename** or **Delete** in **Edit groups…**. Click **Hide bar** to close.

## 5. How to read a problem and decide

<!-- figure:vi_sop_problem -->

1. Click a row or **Details** in **Needs attention**. The panel opens with **Back** and breadcrumbs, callout 1.
2. Read **Next step**, callout 2, for the immediate action.
3. Read **What it hits**, callout 3, for affected VMs, **P1** / **P2** / **P3** chips, domain controllers, hosts, and related warnings.
4. Read **Guide**, callout 5, for **What this means**, **Check first**, and **Then**. Click **Hide** or **Show** to fold it, and click dotted **?** words for meanings.
5. Check **Where it sits** to trace hosts, datastores, volumes, and aggregates. Click any box to open it.
6. Expand **raw alerts behind this row** for underlying alert text and age.
7. Click **Ask ACT about this**, callout 4, to ask ACT with this problem prefilled. Click **Clear** on the marked bar to remove highlighted rows.
8. Click **Expand volume**, **NetApp snapshots**, or **SnapMirror page** when shown. With actions enabled and the **Run** right, click **Maintenance mode** or **Unmanage / Re-manage**, pick an action, fill **Duration** and **Reason / ticket**, and click **Run action**. Otherwise the header shows **Read-only**.
9. Click **Feedback**, pick **Useful**, **Wrong**, or **Noisy**, add an optional note, and click **Send feedback**. Portal admins can check **More > Feedback log** or **Open the feedback log**.
10. Click **Back**, **×**, or press **Esc** to close.

## 6. How to pin and unpin items

Needs the right: **Pin**. Without it, **Pinned** items are read-only on **Overview** and **TV view**.

1. Open **NetApp**, the **VMware** datastores table, or a datastore, volume, or aggregate detail panel.
2. If you have the **Pin** right, click **Pin**. It changes to **Pinned**, appears on **Overview** for the team, and shows **Undo** for six seconds.
3. On **NetApp**, tick checkboxes and click **Pin** or **Unpin** on the tick bar, or click **Clear ticks**.
4. Click **Pinned** to unpin one item, or click **Arrange** on **Pinned** on **Overview**.
5. In **Arrange**, drag the grip or click arrows to reorder, click **Unpin** to remove, and click **Done**.
6. Maximum is 40 pins; **Overview** shows eight and folds extras behind **more pins** and **Show fewer pins**. **Not found** stays until confirmed gone and removed with **Unpin**.

## 7. How to hide or ignore something and bring it back

Needs the right: **Hide**. Without it, **Hidden and ignored** is read-only. Unpinning and hiding also needs **Pin**.

<!-- figure:vi_sop_hide -->

1. If you have the **Hide** right, click **Hide** on an aggregate, volume, LUN, or datastore row, or **Hide or ignore** in its details. On **NetApp**, tick several rows and click **Hide or ignore**.
2. Pick **Hide** to remove it from the page and counts, or **Ignore** to keep it grey and out of counts, callout 1. Hiding an aggregate hides its volumes; ignoring keeps them counted.
3. Pick **Why** and optionally **Until** or **End date**, callout 2. For **Other**, add a short note.
4. Keep **Bring it back if it turns critical** on, callout 3, unless it must stay quiet when critical. Click **Save for the team**, callout 4. For pinned items, click **Unpin and hide**, then **Confirm: unpin then hide**, or pick **Ignore**.
5. To cover a group or future items, filter and click **Make these a rule**, or open **Hidden and ignored > Rules > + Add a rule**. Pick the group, check the preview, set **Why** and **Until**, and click **Save the rule for the team**.
6. Click the **hidden · ignored** chip beside the tabs to open **Hidden and ignored**. Switch **Objects**, **Rules**, and **History**, and filter **Objects** by **All**, **Hidden**, **Ignored**, **Critical**, or **Ends soon**.
7. Click **Bring back** on a row, in **Change**, or on ticked rows to restore. Click **Bring back only this one** or **Not this one** under **Rules** for one exception; click **Remove rule** to delete a rule.
8. **E-mail reports still list these objects.**

### Acknowledge or hide rows in Needs attention

<!-- figure:vi_sop_attention -->

1. Click **Acknowledge** on a row, callout 1, add an optional 60-character note and click **Save**. It shows who and when, moves to **Being worked** and leaves red counts, center cards and **TV view**.
2. Click **Undo**, callout 4, to restore it. It also ends if the problem worsens or clears.
3. Click **Hide** on a row, callout 1, pick **Hide or ignore this one** if a menu opens, then follow steps 2–4 above. Critical rows read **Bring it back if it gets worse**; broken copies need an end date within 30 days.
4. Open a group, callout 2, tick members and click **Acknowledge ticked** or **Hide ticked**, or click **Hide all N like this** for a rule.
5. **Always shown** rows, callout 3, are outages, unreadable items or findings with nothing to hide: acknowledge them; they cannot be hidden.

## 8. How to add, test or remove a source

Needs the right: **Sources**. Without it, **Sources** is read-only.

<!-- figure:vi_sop_sources -->

1. Click **Sources** in the top bar. Filter with **All**, **vCenters**, **NetApp**, and **Needs you**, callout 2.
2. Click **Details** on a row for address, login, version, last read, and origin. **Settings** rows are locked, callout 3; portal sources show **Not in e-mail reports**.
3. If you have the **Sources** right, click **+ Add a vCenter or NetApp**, callout 1. Pick **vCenter** or **NetApp cluster** and enter a DNS **Host name**, never an IP address.
4. Under **Login**, pick a saved AAP credential, click **Read again** to refresh AAP logins, or pick **New login** and enter **Username** and **Password**.
5. Click **Test** and wait for DNS, Port 443, Certificate, Login, and Version to pass. Nothing is added until **Test** passes.
6. Click **Add** to start the first read. **First read running** clears when data arrives.
7. Inside **Details** on a portal source, click **Test again**, callout 4, to recheck login, or **Remove…** and confirm **Remove** to stop reads.

## 9. How to put the page on a wall screen, share, or open reports

### Put the page on a wall screen

1. Click **TV view** in the top bar. The full-screen wall refreshes every 45 seconds without clicks.
2. It shows the headline, gauges, top problems, center lamps, and up to eight **Pinned** items worst first. Hidden criticals show a red banner.
3. Click **Exit TV view** at top right to return.

### Share a summary to Teams

1. Click **More > Share to Teams** to share the active tab verdict.
2. Open any item's **Details** and click **Share to Teams** to copy its card and text.

### Open the matching reports

1. Click **VMware reports** or **NetApp reports** under the header or beside each gauge row.
2. **Reports** opens at that area. Links show only if you can open those reports.

### Use Help and Guide

1. Click **Help** to open **How to read this page** with links to **VI for beginners: the full guide**, **As a PDF**, **SOP: how to use this page**, and **SOP as a PDF**.
2. Click **Guide on** or **Guide off** to toggle tooltips, the live chain card, and **Guide** boxes. Open **Where the old controls went** on **Overview** for moved controls.

## 10. When data looks old or shows Not read

1. Check the feed line beside the tabs. Hover the count or **Not read** chip for timestamp, age, and reason.
2. Never treat **Not read** or grey gauges as OK. Check vCenter or System Manager directly.
3. Click the **feeds not read** chip to open **Sources** and read each fix line.
4. Click **More > Refresh now**. If a red banner appears, click **Retry now**.
5. Click **More > Pause auto-refresh** to hold the screen, or **Resume auto-refresh** to restart 45-second reads. Confirm **every 45 s** or **paused** beside the feed line.

## 11. Reference tables

### Gauges

| Gauge | Green means | Look when |
|---|---|---|
| Hosts up | No host is down | A host disconnects |
| Room for a failure | Clusters of 2+ hosts can lose one | A cluster **Has no spare host** |
| Busiest cluster | Load is below limits | CPU or memory hits a limit |
| Fullest datastore | Below warn limit | Hits its marked limit |
| Fullest aggregate | Below warn limit | Hits its pool limit |
| NetApp disks | No disk problems | A node needs attention |
| Takeover ready | Partners are covered | Takeover is off |
| Copies on time | Copies are current | A copy is late or broken |

### States

| State | Means | Do |
|---|---|---|
| Critical | Down or nearly down | Check impact now |
| Warning | Problem developing | Plan work this week |
| Housekeeping | Low priority | Review weekly |
| OK | Inside limits | Take no action |
| Not read | No fresh reading | Never assume OK |
| None here | No such items here | Take no action |
| Maintenance | Host in maintenance | Confirm work continues |
| Down | Host silent | Check console and restarts |

### What to check first

| What you see | Check first |
|---|---|
| Host down | Check power, LEDs, ping, and VM restarts. |
| Datastore lost or volume/LUN offline | Check volume and LUN state and host access. |
| Storage nearly full | Check which level grew and old snapshots. |
| Copy late or broken | Check planned breaks and active transfers. |
| Disk failed or takeover off | Check spares, rebuilds, and planned work. |
| Overload, no spare host, or HA off | Find the busiest VM and down or maint hosts. |
| Cert, snapshot, host, or ONTAP drift | Check expiry, age, unmanaged, and baseline. |
| vCenter or NetApp unreadable | Check its own web page and **Sources**. |

## 12. Change record

| Version | Date | What changed on the page | SOP chapters changed |
|---|---|---|---|
| 1.204.2 | 2026-12-30 | VMware tab: a maintenance host's open panel no longer stops the refresh | None |
| 1.204.1 | 2026-12-30 | Ask ACT window: move, resize | None |
| 1.204.0 | 2026-12-30 | Needs attention: Acknowledge, Hide, groups | 1, 7 |
| 1.203.0 | 2026-12-29 | Ask ACT answers at once; SOP rewritten as how-to | 1–12 |
| 1.201.0 | 2026-12-29 | Feedback button in the page head | 2 |
| 1.200.0 | 2026-12-29 | Links to VMware and NetApp reports | 1, 9 |
| 1.199.0 | 2026-12-29 | Hide or ignore, rules, LUN list, history | 1–3 |
| 1.198.0 | 2026-12-28 | Sources panel for live vCenters/NetApp | 1–3 |
| 1.197.0 | 2026-12-28 | Short SOP, new Help link text | 1–3 |
| 1.194.0 | 2026-12-28 | Shared pins, volume list, events | 2 |
| 1.191.1 | 2026-12-28 | Own finder/list, Ask ACT on problems | None |
| 1.191.0 | 2026-12-27 | Ask ACT storage and likely causes | None |
| 1.189.1 | 2026-12-27 | Old wall links open VI & NetApp | None |
| 1.189.0 | 2026-12-27 | Overview, gauges, tabs, help, wall | 1–10 |

Every release that changes the page adds a row here. A test checks it.
