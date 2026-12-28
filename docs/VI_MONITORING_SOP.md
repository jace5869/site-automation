# SOP: monitoring VMware and NetApp

Standard operating procedure for watching the virtual infrastructure with **Operations → VI & NetApp** in the portal.
New to VMware or NetApp? Read **VI for beginners** first.

| | |
|---|---|
| **Purpose** | Find problems before users do, and handle each kind the same way every time |
| **Covers** | ESXi hosts, clusters, vCenters, datastores, NetApp storage and the copies between centers |
| **Does not cover** | Problems inside a VM (its operating system or application), backups, network devices |
| **Who** | Whoever is on duty for VI and storage |
| **When** | Every working day, and at every handover |
| **Needs** | A portal login with access to VI & NetApp |

## 1. Fill in once for your site

The portal does not know these. Fill them in on the printed copy, and check them every quarter.

| Role | Does what | Name or team | Phone | Ticket group |
|---|---|---|---|---|
| **On duty** | Does the daily check, opens tickets | | | |
| **VMware owner** | Agrees to changes on hosts, clusters, vCenter | | | |
| **Storage owner** | Agrees to changes on the NetApp and its copies | | | |
| **Hardware support** | Server and disk replacement | | | |
| **Network** | Links between hosts, storage and centers | | | |
| **Portal admin** | Fixes feeds that are not read | | | |
| **Duty manager** | Is told when a P1 service is hit | | | |

The times below are a suggestion. Your site's own rule wins: write it in the last column.

| State | Suggested reaction | Our rule |
|---|---|---|
| **Critical** | Look within 15 minutes, ticket at once, tell the owner by phone | |
| **Warning** | Ticket the same day, solve within the week | |
| **Not read** | Treat like a warning. More than one hour: call the portal admin | |
| **Housekeeping** | At the weekly check | |

## 2. The daily check

About five minutes. Tick each step on the record sheet in chapter 9.

| Step | Do this | Good | Not good |
|---|---|---|---|
| **1** | Open **Operations → VI & NetApp** and read the headline | Nothing needs action now | Go on with step 4 |
| **2** | Top right: were all feeds read, and is the time recent? | All feeds read | A center you cannot see is **unknown**, not OK. Do 5.8 |
| **3** | Look at the eight gauges and the **Pinned** column | All green | Click the gauge or pin that is not green |
| **4** | Open every **Critical** row in **Needs attention** (short rows; **hits** and **next** are inside **Details**). Volumes at or over the warning limit appear as one row: click **Show all N** to filter the **NetApp** tab | None | Chapter 4, for each row |
| **5** | Go through the **Warning** rows. Which are new since yesterday? | None new | Ticket for each new one |
| **6** | Check that every open ticket for this page still has an owner | Yes | Ask in the team |
| **7** | Write the one-line report and sign | | |

One-line report: *"All feeds read. One critical: datastore full at SITEA, ticket open, storage owner informed. Two
warnings, both known."*

**Once a week, also:** look at **Housekeeping** rows, at old VM snapshots, at certificates that end within 60 days, and at
everything with fewer than 30 **days to full**.

## 3. What the gauges and states mean

Green on a gauge means: **everything was read and is inside its limits.** If a part was not read, the gauge is grey, even when the
rest looks fine.

| Gauge | Shows | Amber | Red |
|---|---|---|---|
| **Hosts up** | Hosts that run, out of all hosts | - | A host is down |
| **Room for a failure** | Clusters that can lose one host | A cluster has no spare host | - |
| **Busiest cluster** | The highest CPU or memory use of a cluster | Over the warn limit | Over the critical limit |
| **Fullest datastore** | The datastore closest to its limit | Over the warn limit | Over the critical limit |
| **Fullest aggregate** | The NetApp disk pool closest to its limit | Over the warn limit | Over the critical limit |
| **NetApp disks** | Nodes without a disk problem | Something to check | A node needs a disk |
| **Takeover ready** | Nodes that can cover for their partner | Takeover is switched off | - |
| **Copies on time** | Copies between centers that are up to date | A copy is late | Broken off, or far behind |

The limits are written under the gauge; the thin outer band shows where they are. They come from the portal's settings.

| State | Means | Do |
|---|---|---|
| **Critical** | Down, or about to be | Chapter 4, now |
| **Warning** | Nothing is down yet | Ticket, plan it |
| **Housekeeping** | Small things that can wait | Weekly check |
| **OK** | Read, and inside its limits | Nothing |
| **Not read** | No fresh data. **Never report this as OK.** | 5.8 |
| **None here** | There is nothing of this kind at this center | Nothing |
| **Maintenance** | A host is empty on purpose | Check that the work is still going on |

## 4. When something is critical

Do these in order. Stop and call when a step says so.

1. **Open the row.** Read **What this means** and **What it hits**.
2. **Is a P1 service hit?** Tell the duty manager now, before you look further.
3. **Is it planned?** Look at the change calendar and ask the team. Planned work: note the change number, no ticket.
4. **Do the "Check first" steps.** They only look, and are safe.
5. **Open the ticket** (chapter 6) and write down what you saw.
6. **Call the owner** in chapter 5 for that problem. Changes are made only after the owner agrees.
7. **Watch the page.** It reads again by itself. The row disappears when the problem is really gone.
8. **Close the ticket** only then, with the cause in one sentence.

**Several rows at once?** Start with the lowest layer: the NetApp first, then datastores, then hosts, then VMs. A fault
below makes everything above it look broken.

**A whole center is red or unknown?** Do not work through the rows. Call network and the duty manager: it is probably
the link or the power.

## 5. Who must agree to what

The panel on the page has the full steps. These are the decisions.

### 5.1 Host is down

- **Check first:** power and hardware lights on the server's console (iLO or iDRAC), ping, did its VMs restart elsewhere?
- **Call:** hardware support when it is off or faulty; network when it is on but does not answer.
- **VMware owner agrees to:** restarting the management agents, and taking the host out of the cluster.
- **Never:** put a second host of that cluster into maintenance.

### 5.2 Datastore cannot be reached, or a volume or LUN is offline

- **Check first:** is the volume online and not full? Do all hosts lose it, or only some? What was changed today?
- **Call:** the storage owner, and network when the storage address does not answer.
- **Storage owner agrees to:** bringing a volume or LUN back online and changing export rules.
- **Never:** remove the datastore from vCenter while VMs are on it.

### 5.3 Storage is nearly full

- **Check first:** which layer is full (aggregate, volume, datastore), and what grew? Old snapshots?
- **Call:** the storage owner. Under 14 days to full is work for this week.
- **Storage owner agrees to:** growing or moving a volume, and deleting any snapshot. Growing is a portal job with a form.
- **Never:** delete a NetApp snapshot because it is old. A copy or a clone may depend on it.

### 5.4 Copy is late or broken off

- **Check first:** did someone break it on purpose (a recovery test, a change)? Is the copy in use? Is a transfer running?
- **Call:** the storage owner.
- **Storage owner agrees to:** every resync.
- **Never:** resync a copy without asking. Everything written on the copy since the break is lost.

### 5.5 Failed disk, or takeover switched off

- **Check first:** how many spares are left, and is the rebuild running? For takeover: is planned work going on?
- **Call:** hardware support for the disk. The storage owner at once when no spare is left, or a second disk fails.
- **Storage owner agrees to:** switching takeover on again.

### 5.6 Host or cluster is overloaded, has no spare host, or HA is off

- **Check first:** one host or the whole cluster? Which VM uses the most? Is a host down or in maintenance? HA off: who
  switched it off, and is that work still going on?
- **Call:** the VMware owner, and the VM's owner when one VM is the cause.
- **VMware owner agrees to:** moving VMs, and switching HA on again. A cluster that is always near its limit is a request for capacity.

### 5.7 Certificate ends, old snapshot, host unmanaged, other ONTAP version

- **Certificate:** plan the renewal with the VMware owner, at least two weeks before the end date.
- **Old VM snapshot:** ask the VM's owner, then delete it outside working hours.
- **Host unmanaged in SolarWinds:** is the work over? Then manage it again, or nobody is warned when it fails.
- **Other ONTAP version:** no hurry. The storage owner plans it into the next upgrade.

### 5.8 vCenter or NetApp cannot be read

- **Check first:** does its own web page open?
- **It opens:** the page is blind, the system is fine. Call the portal admin (usually the read account's password).
- **It does not open:** treat it as an outage. Call its owner.
- **Until it is read again:** look at that center in vCenter or System Manager, and write "not read" in the report.

## 6. The ticket

The panel shows all of this. **Share to Teams** copies most of it in one click.

| Field | Write |
|---|---|
| **Title** | Center, name and problem exactly as on the page: *SITEA - datastore ds-example-01 is 96% full* |
| **Since** | When it was first seen |
| **What it hits** | Number of VMs and the P1 services |
| **Checked** | What you looked at, and what you saw |
| **Needed** | Which decision or work, and from whom |

One ticket per row. When the page puts a host and its cluster in one row, that is one problem and one ticket.

## 7. Escalate

Go up one step when one of these is true. Do not wait for the next one.

| When | Tell |
|---|---|
| A P1 service is hit | Duty manager, at once |
| The owner does not answer within 15 minutes | Their deputy, then the duty manager |
| It gets worse: a second host, a second disk, another center | Owner and duty manager |
| A critical row has had no progress for one hour | Duty manager |
| You think somebody changed something without permission | Security, before you change anything |

## 8. Handover

The person who leaves tells the person who comes, with the page open:

1. Is everything read?
2. Every critical row: ticket number, who works on it, what is the next step.
3. New warnings since the last handover.
4. Planned work in the next shift: which hosts or storage will look broken on purpose.
5. Hosts in maintenance or unmanaged, and until when.

Both sign the record sheet.

## 9. Record sheet

Print one per week. Write **OK**, or the ticket number.

| Check | Mon | Tue | Wed | Thu | Fri | Sat | Sun |
|---|---|---|---|---|---|---|---|
| All feeds read | | | | | | | |
| Gauges | | | | | | | |
| Critical rows | | | | | | | |
| New warnings | | | | | | | |
| Tickets have an owner | | | | | | | |
| Weekly part done | | | | | | | |
| Time | | | | | | | |
| Checked by | | | | | | | |
| Handed over to | | | | | | | |

## 10. Keep this document right

| | |
|---|---|
| **Review** | Every quarter, and after every incident in which this page did not help |
| **Approved by** | |
| **Date** | |
| **Next review** | |
