# SOP: monitoring VMware and NetApp

**Operations > VI & NetApp** shows problems and services. New here? Read **VI for beginners**.

## 1. What things are

| Part | What it shows | What a click does |
|---|---|---|
| Overview | Problems and unread feeds | Shows gauges and lists |
| VMware | Host and datastore counts | Lists clusters and datastores |
| NetApp | Aggregate and volume counts | Lists storage and copies |
| Right now | Urgent work | Read only |
| Gauges | Counts and worst percentages | Opens the item or its tab |
| Needs attention | Causes, worst first | **Details** shows impact |
| Volume warnings | Fullest warning volumes | **Show all** or **Show it** filters |
| Pinned | Space and days to full | Opens the item |
| Centers | Site health | Opens the selected system |
| How the parts hang together, live | Hosts to storage | Box or badge opens item |
| Where the old controls went | Tool locations | Expands list |
| Feed line | Data age or unread feeds | Hover for ages and reasons |
| Find host, VM, datastore, volume | Matches in view | Opens item or VM host |
| Help | States, steps and guides | Opens guides and PDFs |
| Sources | vCenters and NetApp | Opens Sources panel |
| Hidden and ignored | Excluded counts | Opens list, rules, history |
| Hide | Item or group status | Opens **Hide or ignore** |
| TV view | Wall, up to eight pins | **Exit TV view** returns |

| Gauge | Green means | Look when |
|---|---|---|
| Hosts up | No host down | A host disconnects |
| Room for a failure | Clusters of 2+ can lose one | **Has no spare host** |
| Busiest cluster | Load below limits | CPU or memory hits limit |
| Fullest datastore | Below warn level | Hits marked limit |
| Fullest aggregate | Below warn level | Hits pool limit |
| NetApp disks | No disk problems | Node needs attention |
| Takeover ready | Partners covered | Takeover is off |
| Copies on time | Copies current | Copy late or broken |

| State | Means | Do |
|---|---|---|
| Critical | Down or nearly down | Check impact now |
| Warning | Problem developing | Plan work this week |
| Housekeeping | Low priority | Review weekly |
| OK | Within limits | Nothing |
| Not read | No fresh reading | Never assume OK |
| None here | No such items here | Nothing |
| Maintenance | Host in maintenance mode | Confirm work continues |
| Down | Host disconnected or silent | Check console |

## 2. How to operate

### Every working day

1. Check the headline, the feed line and the center filter under **More**.
2. Open any gauge or pin that is not green.
3. In **Needs attention**, unfold extra volumes. Check **Details** for each critical row.
4. Check for planned work. Use the table below for what to check first.
5. Review new warnings. Confirm recovery before closing tickets.

### Once a week

Review old VM snapshots, certificates with 30 days or less left and storage with 30 days or less to full.

| What you see | Check first |
|---|---|
| Host down | Power, hardware lights, ping, VM restarts |
| Datastore lost or volume/LUN offline | Volume online? Which hosts lost access? |
| Storage nearly full | Which layer grew? Old snapshots? |
| Copy late or broken | Planned break? Transfer running? |
| Disk failed or takeover off | Spares, rebuild or planned work |
| Overload, no spare host or HA off | Busiest VM, hosts down or in maintenance |
| Certificate, snapshot, host or ONTAP | Expiry, age, unmanaged host or version |
| vCenter or NetApp unreadable | Does its own page open? |

### Pins

Admins and viewers with **Pin** in **Admin > Access** edit the shared list.
Press **Pin** to add or **Pinned** to remove.
**Not found** stays pinned until confirmed gone.

### Sources

Admins and users with **Sources** in **Admin > Access** add, test and remove portal sources.
Test first; settings sources stay locked. Portal sources show live here and in tables, not in e-mail reports.

### Hidden and ignored

With **Hide** in **Admin > Access**, pick **Hide** (off page) or **Ignore** (grey, not counted); e-mail reports still list these objects.
Pick a reason, end date and **Bring it back if it turns critical** (on by default).
Pinned items allow **Ignore**; **Unpin and hide** needs **Pin** and **Hide**.
Use **Rules** for groups, **Bring back** to restore; readers see who and why.

### Data looks old or Not read

Hover over the unread feed count for each feed's age and reason. Try **More > Refresh now**.
Check vCenter or System Manager. If still unread, tell the portal admin.

## 3. Change record

| Version | Date | What changed on the page | SOP chapters changed |
|---|---|---|---|
| 1.199.0 | 2026-12-28 | Hide or ignore objects, rules, LUN list, history | 1–3 |
| 1.198.0 | 2026-12-28 | Sources panel for live vCenters and NetApp | 1–3 |
| 1.197.0 | 2026-12-28 | Short how-to-use SOP, new Help link text | 1–3 |
| 1.194.0 | 2026-12-28 | Shared pins, volume list and clearer events | 2 |
| 1.191.1 | 2026-12-28 | Own finder and list, Ask ACT on problems | None |
| 1.191.0 | 2026-12-27 | Ask ACT covers storage and likely causes | None |
| 1.189.1 | 2026-12-27 | Old wall links open VI & NetApp | None |
| 1.189.0 | 2026-12-27 | Overview, gauges, tabs, help and wall view | 1–10 |

Every release that changes the page changes this SOP and adds a row here.
A test stops the release otherwise.
