# SOP: monitoring VMware and NetApp

**Operations > VI & NetApp** shows problems and affected services.

New here? Read **VI for beginners** first.

## 1. What things are

| Part | What it shows | What a click does |
|---|---|---|
| Overview | Problems and unread feeds | Shows gauges and lists |
| VMware | Host and datastore counts | Lists clusters and datastores |
| NetApp | Aggregate and volume counts | Lists storage and copies |
| Right now | Urgent work | Read only |
| Gauges | Counts and worst percentages | Opens the item or its tab |
| Needs attention | Causes, worst first | **Details** shows impact |
| Volume warnings | Fullest warning volumes | **Show all** or **Show it** filters NetApp |
| Pinned | Space and days to full | Opens the item |
| Centers | Site health | Opens the selected system |
| How the parts hang together, live | Hosts to storage | Box opens list, badge opens issue |
| Where the old controls went | Tool locations | Expands list |
| Feed line | Age of the data, or unread feeds | Hover an unread count for ages and reasons |
| Find host, VM, datastore, volume | Matches in the current view | Opens the item or the VM's host |
| Help | States, steps and guides | Opens guides and PDFs |
| Sources | vCenters and NetApp clusters | Opens the Sources panel |
| TV view | Wall display with up to eight pins | **Exit TV view** returns to the page |

| Gauge | Green means | Look when |
|---|---|---|
| Hosts up | No host down | A host disconnects |
| Room for a failure | Every cluster with two or more hosts can lose one | A cluster **has no spare host** |
| Busiest cluster | Load below limits | CPU or memory hits its limit |
| Fullest datastore | Space used below warning level | Usage reaches the marked limit |
| Fullest aggregate | Pool usage below warning level | The pool reaches its limit |
| NetApp disks | No disk problems | A node needs attention |
| Takeover ready | Nodes can cover their partners | Takeover is off |
| Copies on time | Copies are current | A copy is late or broken |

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

### Data looks old or Not read

Hover over the unread feed count for each feed's age and reason. Try **More > Refresh now**.
Check vCenter or System Manager. If still unread, tell the portal admin.

## 3. Change record

| Version | Date | What changed on the page | SOP chapters changed |
|---|---|---|---|
| 1.198.0 | 2026-12-28 | Sources panel for live vCenters and NetApp | 1–3 |
| 1.197.0 | 2026-12-28 | Short how-to-use SOP, new Help link text | 1–3 |
| 1.194.0 | 2026-12-28 | Shared pins, volume list and clearer events | 2 |
| 1.191.1 | 2026-12-28 | Own finder and list, Ask ACT on problems | None |
| 1.191.0 | 2026-12-27 | Ask ACT covers storage and likely causes | None |
| 1.189.1 | 2026-12-27 | Old wall links open VI & NetApp | None |
| 1.189.0 | 2026-12-27 | Overview, gauges, tabs, help and wall view | 1–10 |

Every release that changes the page changes this SOP and adds a row here.
A test stops the release otherwise.
