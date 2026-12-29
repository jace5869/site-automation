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
| Reports | VMware and NetApp reports | Opens Reports at that area |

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
2. Open any gauge or pin that is not green. In **Needs attention**, check **Details** for each critical row.
3. Check for planned work. Confirm recovery before closing tickets.
4. If something on the page is wrong or noisy, press **Feedback** in the page head, pick **Useful**, **Wrong** or **Noisy** and add a note.

### Once a week

Review old VM snapshots, and certificates and storage with 30 days or less left.

| What you see | Check first |
|---|---|
| Host down | Power, lights, ping, VM restarts |
| Datastore lost or volume/LUN offline | Volume online? Hosts lost access? |
| Storage nearly full | What grew? Old snapshots? |
| Copy late or broken | Planned break? Transfer running? |
| Disk failed or takeover off | Spares, rebuild, planned work |
| Overload, no spare host, HA off | Busiest VM, hosts down/maint |
| Cert, snapshot, host or ONTAP | Expiry, age, unmanaged, version |
| vCenter or NetApp unreadable | Does its own page open? |

### Pins

People with **Pin** press **Pin** to add and **Pinned** to remove. **Not found** stays until confirmed gone.

### Sources

People with **Sources** test first, then add or remove live sources. E-mail reports do not read them.

### Hidden and ignored

With **Hide**: **Hide** takes an item off the page, **Ignore** leaves it in grey; neither counts. Give a reason, and an end date if wanted. **Bring it back if it turns critical** is on. A pinned item needs **Unpin and hide**. **Hidden and ignored** opens the list, **Rules** and **Bring back**. E-mail reports still list these objects.

### Data looks old or Not read

Hover over the unread count for age and reason. Try **More > Refresh now**, then tell the portal admin.

## 3. Change record

| Version | Date | What changed on the page | SOP chapters changed |
|---|---|---|---|
| 1.201.0 | 2026-12-29 | Feedback button in the page head | 2 |
| 1.200.0 | 2026-12-29 | Links to VMware and NetApp reports | 1 |
| 1.199.0 | 2026-12-29 | Hide or ignore, rules, LUN list, history | 1–3 |
| 1.198.0 | 2026-12-28 | Sources panel for live vCenters/NetApp | 1–3 |
| 1.197.0 | 2026-12-28 | Short SOP, new Help link text | 1–3 |
| 1.194.0 | 2026-12-28 | Shared pins, volume list, events | 2 |
| 1.191.1 | 2026-12-28 | Own finder/list, Ask ACT on problems | None |
| 1.191.0 | 2026-12-27 | Ask ACT storage and likely causes | None |
| 1.189.1 | 2026-12-27 | Old wall links open VI & NetApp | None |
| 1.189.0 | 2026-12-27 | Overview, gauges, tabs, help, wall | 1–10 |

Every release that changes the page adds a row here. A test checks it.
