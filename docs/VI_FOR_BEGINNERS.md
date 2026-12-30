# VI for beginners

This guide is for someone new to the virtual infrastructure (VI): VMware on top, NetApp storage underneath.
It explains the words, how to read **Operations → VI & NetApp** in the portal, a five-minute morning check, and
what to do for each kind of problem. You do not need to know vCenter or ONTAP to start.

Looking is always safe: the page only reads vCenter and NetApp. **Acknowledge** and **Hide** change only what the
team sees on the page. A button that changes something opens **Actions**, where the change
is described first and approved if your site asks for that.

## 1. The picture in one minute

A virtual machine (VM) needs two things: a server to run on and disk space to live on.

| Layer | What it is | When it fails |
|---|---|---|
| **Service** | What people use, for example the ticket system. It runs on one or more VMs. | People call |
| **VM** | A server made of software | Its service is slow or down |
| **Host** | The physical server that runs the VMs (ESXi) | Its VMs restart on other hosts, usually within minutes |
| **Cluster** | A group of hosts that cover for each other | No room left for the next failure |
| **Datastore** | The disk space the hosts give to the VMs | VMs freeze, or cannot write when it is full |
| **Volume** | A slice of NetApp storage. Usually one volume is one datastore. | Its datastore is gone or full |
| **Aggregate** | The pool of disks the volumes are cut from | Every volume in it can run out of space |
| **NetApp node** | The storage controller. Nodes work in pairs. | Its partner takes over |

Read it from top to bottom to see what something **needs**, and from bottom to top to see what a failure **hits**.
On the page this is called **Where it sits**.

**vCenter** is the server that manages the hosts. When vCenter is down, the VMs keep running; you just cannot see
or manage them.

A **center** is one of your sites. The page groups everything by center.

## 2. How to read the page

Work from the top down. You can stop as soon as you know enough.

1. **The headline** says in one sentence whether something needs action now.
2. **The gauges** show the worst value of each kind, four for VMware and four for NetApp. The thin outer band marks the
   limits. A grey piece was not read. Click a gauge to open what is behind it.
3. **Needs attention (left) and Pinned (right):** *Needs attention* lists the problems, worst first, as short rows
   (open **Details** for what it **hits** and what to do **next**). Volumes at or over their warning limit are rolled into one
   row with **Show all N**. *Pinned* shows up to 8 aggregates, volumes or datastores pinned for the whole team (drag or
   **Arrange** if you have the **Pin** right). A pin that cannot be read stays grey; a removed item says **Not found**.
4. **The center cards** sit below and show each site: VMware state, NetApp state, and the worst thing there.
5. **Click a row.** A panel opens with what it means, what to check first, what to do then, and where it sits.
6. **To get back:** the **Back** button in the panel, or the **Esc** key. The **Overview** tab is always the main page.

The **VMware** tab shows hosts, clusters and datastores; the **NetApp** tab opens with one **Aggregates and volumes**
list where you can search, filter, tick several items and pin them to the overview. Use them, or the search box, to
look up one host, VM or datastore.

| You see | It means | What you do |
|---|---|---|
| **Critical** (red, dot) | Something is down, or about to be | Open it now |
| **Warning** (amber, triangle) | Nothing is down yet | Plan it, this week |
| **Housekeeping** (violet, ring) | Small things that can wait | When there is time |
| **OK** (green, check) | Read and inside its limits | Nothing |
| **Not read** (grey) | The portal has no fresh data. **It does not mean OK.** | Find out why it is not read |
| **None here** (grey line) | There is nothing of this kind at this center | Nothing |

Every state has a word and a sign as well as a color.

**P1, P2 and P3** beside a service say how important the service is, not how bad the problem is. P1 = the site
cannot work without it.

Words with a small **?** explain themselves: click them. **Guide** at the top shows or hides the step-by-step help.
**Help** opens a short version of this chapter. **Sources** beside **Help** lists the vCenters and NetApp clusters
this page reads; users with the **Sources** right can add, test and remove portal sources there.

## 3. The five-minute morning check

Do it in this order. Write down only what is new since yesterday.

1. **Open Operations → VI & NetApp.** Read the headline.
2. **Is everything read?** Top right it says how many feeds were read and how old the oldest one is. If one is late
   or missing, that center is unknown. Do not report it as OK.
3. **Critical rows:** open each one. Do what is under **Check first**; those steps only look. Then tell the owner,
   or open the ticket.
4. **Warnings:** look for new ones and for anything with a small number of **days to full**. Under 14 days is work
   for this week.
5. **Copies:** open the **NetApp** tab. Is any copy broken off or late? A late copy means older data after a disaster.
6. **Room for one failure:** open the **VMware** tab. Does any cluster say **N+1 lost**? Then one more failed host
   would leave VMs down.
7. **Report** it in one line, for example: *"All feeds read. One critical: datastore full at SITEA, storage team
   informed. Two warnings, both known."*

Nothing critical and everything read? Then you are done.

For the daily check and what to check first, see [SOP: monitoring VMware and NetApp](VI_MONITORING_SOP.md).

## 4. Before you change anything

- **Check first** steps only read. You can do them at any time.
- **Then** steps are changes. They say who must agree. If you are not sure, ask first.
- Three things that look harmless and are not:

| Do not | Why |
|---|---|
| Resync a broken-off SnapMirror copy without asking | It throws away everything written on the copy. Somebody may be using it for a test. |
| Delete a NetApp snapshot because it is old | It may be the base of a copy or a clone. |
| Put a second host into maintenance while one is down | The cluster may have no room for its VMs. |

## 5. What to do for each problem

The panel on the page has the full steps. This is the short version.

| Problem | Look at this first | Usually ends with |
|---|---|---|
| **Host is down** | Is it powered on (iLO or iDRAC)? Does it answer a ping? Did its VMs come back on other hosts? | A hardware case, or a network fix |
| **Datastore cannot be reached** | Do the hosts reach the NetApp data address? Is the volume online? What was changed today? | Undoing a network or export change |
| **Storage nearly full** | Which layer is full: aggregate, volume or datastore? Start with the lowest layer: a full aggregate stops the ones above. | Growing the volume, or moving one |
| **Copy is late or broken off** | Who broke it, and is the copy in use? For a late copy: is a transfer running? | Waiting, or a resync after the storage owner agrees |
| **Failed disk** | How many spare disks are left? Is the rebuild running? | A disk replacement case |
| **Takeover is off** | Is planned work going on at the NetApp? | Turning it back on after the work |
| **Host is overloaded** | Only this host, or the whole cluster? Which VM uses the most? | Moving a VM, or a request for capacity |
| **HA is off, or no spare host** | Is work going on, or is a host in maintenance? | Switching HA on again after the work, or a request for capacity |
| **LUN is offline** | Is its volume online and not full? Did someone switch it off on purpose? | The storage owner bringing it online |
| **Certificate ends soon** | Who renews it, and when is the change window? | A renewal before the end date |
| **vCenter or NetApp cannot be read** | Does its own web page open? Is the portal's read account locked? | A password fix, or a restarted service |
| **Old VM snapshot** | Does the owner still need it? | Deleting it outside working hours |
| **Host is unmanaged in SolarWinds** | Is the planned work over? | Managing it again |
| **Other ONTAP version** | Is an upgrade going on? | The next planned upgrade |

## 6. When you call somebody

Have these five things ready. The panel shows all of them, and **Share to Teams** prepares them as a message.

1. **What** is broken: the name exactly as the page shows it.
2. **Where:** the center.
3. **Since when.**
4. **What it hits:** the number of VMs and the P1 services.
5. **What you already checked** and what you saw.

**Ask ACT** can help with the question *"what does this mean?"*. It does not change anything by itself.

## 7. Words

| Word | Meaning |
|---|---|
| **ESXi** | The VMware software on a physical server. That server is a host. |
| **HA** | High availability. VMs of a dead host restart on the others. |
| **DRS** | Moves running VMs between hosts to share the load |
| **vMotion** | Moving a running VM to another host, without stopping it |
| **N+1** | The cluster can lose one host and still run everything |
| **Maintenance mode** | The host is emptied on purpose so that it can be worked on |
| **ONTAP** | The software on the NetApp |
| **SVM** | The part of the NetApp that serves the data to the hosts |
| **NFS** | The way a host mounts a NetApp volume as a datastore |
| **SnapMirror** | A copy of a volume at another center |
| **Lag** | How old that copy is |
| **Broken off** | The copy no longer updates |
| **Snapshot** | The state of a volume or a VM at one moment. It is not a backup. |
| **Snap reserve** | Space in a volume kept for its snapshots |
| **Spare** | A disk that waits to replace a failed one |
| **Takeover** | One NetApp node does the work of its failed partner |
| **Days to full** | At today's growth, when the space runs out. An estimate. |
| **Feed** | A system the portal reads: a vCenter, a NetApp cluster, SolarWinds |
