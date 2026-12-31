# The site portal

One web place for the reports and what people may start from them. People open it with their card (CAC):

- **The report website**, at `/portal/reports/`: the same pages the report jobs write. A report's files there (1.79.8:
  an answer file, a workbook) are saved when opened, never shown in the browser. Add `#area=<slug>` (or `?area=<slug>`)
  to jump straight to an area, such as `/portal/reports/#area=vmware` or `/portal/reports/#area=network-and-storage`;
  unknown areas are ignored.
- [**Ask ACT**](PORTAL_ASK_ACT.md) lets readers ask about a report or a container with **Alt+A** (Demands use ACT review). Review the masked evidence and follow citations to the source.

  On **VI & NetApp**, ask “What is HA?” for an explanation or “How do I turn on HA?” for checks and numbered steps.
  The model gives general guidance for vSphere, ESXi, vCenter, NetApp ONTAP and the page. Check your version before acting.
  ACT makes no changes. A follow-up like “only in SITEA” still narrows your last live list.

  On screens wider than 950 px you can move the Ask ACT window by dragging its title bar, resize it from the bottom-right corner, and drag the divider between the question list and the answers (on screens wider than 1100 px). With focus on any grip, arrow keys move or resize in 16 px steps (Shift for 64 px). The browser remembers the place, size and list width; choose **Reset window** in the title bar or double-click the title bar to put everything back.
- **Actions**: a report's button opens a confirm page with the values filled in. The person presses **Run**, and AAP
  runs the workflow or job template behind it. Only the actions you list exist.
- **The Jobs page**, at `/portal/jobs`: a list of what they started on the left, the job on the right. A job that runs is
  followed live, in plain words (*Watching a job run*, below).
- **Approvals**, at `/portal/approvals`: the listed workflows waiting for a decision. Approvers press Approve or Deny.

On the **Reports** index and every report you open through the portal, select the site name to go home
or use the bar to visit any page you have access to, **Admin** included if you are allowed. Select your name for
**My access**, **Docs** and the look and colour controls. The bar scrolls away and is hidden in print. This works for
older runs too, without rerunning a job. The separate report website, downloads and emails stay unchanged.

It lives **behind the reverse proxy you have** - STIG Manager's nginx - at **`/portal/`**:
`https://stigman.yoursite.mil/portal/`. That nginx already does TLS and checks the card's certificate (mTLS). For a
server of its own, the portal can bring its own nginx instead (*Its own nginx*, below).

| Job template | Playbook | Credentials |
|---|---|---|
| Site portal - deploy | `playbooks/site_portal_deploy.yml` | Machine, Red Hat Ansible Automation Platform (the portal's own account, with a token) (Container registry login (hosts): optional) |

## To fix and Start

Open **To fix** in the bar to see problems you can act on. Critical problems come first, then warnings.
Within each level, the oldest comes first. The number leaves out information and reports that have only
got worse. A linked ticket appears on the problem's line. If a source cannot be read, check its warning
before treating an empty list as an all clear. The portal keeps your list for 45 seconds.

The button appears only where its lines belong (1.191.1): the whole list on **Actions**; your failed runs
on **Jobs**; your due tickets on **Ticket insights**; storage problems on **NetApp snapshots** and
**SnapMirror**. Each of these says how many more are on Actions. **VI & NetApp** has its own list at the top
of the page. Zero Trust, Demands, Approvals, Admin and the other pages show no To fix.

The list uses **VI & NetApp**, late or worsening reports, findings with actions from the latest published
report, your due tickets in **Ticket insights**, and your failed runs in the last three days. A successful
repeat of the same action on the same target clears the failure. Running jobs and approvals have their own
badges. A report needs its published JSON for the portal to read individual findings. When the file is
missing or belongs to another run, Findings says that some readings are missing. Your tickets need the
assignee names in the queue: set `servicenow_insights_portal_queue_assignee: true` for the ticket insights
job. While it is off, the list says so.

Open the source for evidence. **Troubleshoot** fills in the host and, when the survey asks, the problem area.
**Renew** opens the platform's request form. Follow the instructions on certificates renewed by hand. **Copy** only copies text.
The standard VMware renewal job covers **all due certificates**. **To fix** shows **Expand** only for a
single direct link. It opens the form in Check mode with the target selected. For a pick list or the reason
Expand is unavailable, open the details in **VI & NetApp**. **NetApp snapshots** narrows the list to that cluster and volume. Use **Clear filter** to see
the full list. Opening any of these links leaves the decision to run a job with you.

**Actions** is the default at `/portal/`. To open **To fix** there instead, choose **Start** under
**Admin > Appearance > First page** and save. Start also shows your last five runs and why actions are off.
The separate **To fix** button disappears. `/portal/actions` always opens Actions. The deployment setting
`portal_start_page` defaults to `false` and seeds the choice. Saving it in Admin applies site wide and
records the change in the portal log.

## Find a host

Open your name in the bar for your card name, Look, colours, My access (when enabled) and Docs.

**Find a host** sits in the bar of Actions, a job form, Jobs and Containers - the pages where you pick a host
next (1.191.1). **VI & NetApp** has its own finder for hosts, VMs, datastores and volumes under its title.
Type at least two characters in **Find a host**, for example `we` for `web01.corp.example.mil`. Use the arrow
keys and Enter to open a match. Esc takes you back to the search. Each section shows up to eight matches. Choose an inventory host
to see a headline and a link for each available check, including health, patching, VMware and containers.
The open count comes from your last To fix list. You can also search action titles, report titles and
ticket numbers. A host must match the inventory exactly before the portal opens its page.

**Who sees what** follows the source page. Inventory suggestions require the same access as the host picker
on the portal. A grant for just one template does not open the inventory. You see only reports you can open,
and a protected report still needs its page permission. Ticket information requires Ticket insights access.
Only tickets assigned to your card name count as yours. Missing permissions leave out that source, its
count and its links. A job button requires permission to run that template.

## Job groups and scheduled runs

Actions, runs and approvals use the same groups in order. They are **Linux**, **Windows**, **STIG**,
**VI & storage**, **Certificates**, **Network**, **Tickets**, **ACT**, **Admin** and **Other**.
Active Directory is under Windows. VMware, Horizon and NetApp are under VI & storage. The portal checks
the area label, playbook or catalogue, site rule and template name in that order. A known vCenter or
Windows credential can fill the gap. Grouping grants no access.

Moving an action to a group only changes how the page lists it. On **Jobs**, combine a group with a status.

Open **Jobs > Scheduled** for templates you may View or Run. Times use Europe/Berlin. The list refreshes
from AAP every five minutes. A run is late more than 30 minutes after its expected time. A disabled schedule
also shows as late if the report index still expects it. A View grant lets you inspect the schedule.
Run permission opens the form, and the report link uses your usual report rights.

## Docs page

Open **Docs** from your name in the bar at `/portal/docs`. Every signed-in portal user can browse the
library by area or search for a title, section heading or phrase. Press **Enter** to open the
first search result. **On this page** jumps to a section of the current document. Copy the
document or section URL to share it with another portal user.

**Download PDF** saves the matching guide when one is available. **Site portal - deploy** copies
the Markdown files and PDFs from the project to the server so the library works offline.

## What it may do

The portal starts only what the actions file lists, only with values its rules allow:

1. **Only listed actions.** `roles/site_portal_stack/files/actions.yml` (or the setting `portal_actions`) lists each
   action: its title, its AAP workflow or job template by name, and the values it takes. Any other name answers
   *There is no action ... here*.
2. **Only listed values.** Each value is checked against its rule twice: on the confirm page, and again when Run
   sends it. A host must be in the AAP inventory `portal_inventory`. A choice must be one of its list. A text must
   fit its length and, when the action names one, its pattern. A value the action does not list is refused.
3. **No template braces.** AAP renders Jinja in extra vars when a playbook reads them. So the portal refuses `{{`,
   `{%` and `{#` in every value - also with spaces or invisible characters between, and in look-alike (full-width)
   braces.
4. **Access by role.** The view lists control who can enter the portal. The run lists and each action's
   own `who` control Run. The Admin page adds per-template run and approval groups.
5. **The portal's own AAP account.** It needs Execute on the listed workflows and templates, Approve on those with
   an approval node, and Read on `portal_inventory`. To list the findings of the report jobs (*Pick a host, then a
   finding*) it also needs **Auditor** on the organization. Never a write role (step 2).

**What AAP gets with a launch:** the checked values as extra vars, `portal_requested_by` (the person's name from
their card), and the limit when the action sets one. Nothing else.

## Who may do what

Every person needs a verified card. Each role accepts exact card CNs and members of its configured AD groups.

| Role | Settings | Access |
|---|---|---|
| View | `portal_viewers`, `portal_view_groups` | Open portal pages and APIs, including reports and the wall in kiosk mode. Individual job visibility still applies. |
| Run | `portal_runners`, `portal_run_groups` | View the portal and run every action that has no `who` list of its own. An action with a `who` list runs only for those people and the template’s own run groups - the general run lists never override it. |
| Approve | `portal_approvers`, `portal_approve_groups` | View the portal and approve or deny eligible workflows. A workflow can also grant approval through its own AD groups. |
| Admin | `portal_admins`, `portal_admin_groups` | View the portal and open the Admin page (`/portal/admin`) to manage template access. Does **not** grant run access (run requires `portal_runners`, `portal_run_groups`, or template run access). With both lists empty, nobody may open the Admin page. |

With both view lists empty, any verified card may view the portal. Set either list to restrict entry to people
with view, run, approve or admin access, including members of a template’s own groups. With both run lists empty,
the default run rule allows anyone with view access. Set a run list and check each action’s `who` to give people view-only access.

**1.133.0 names.** `portal_viewers`, `portal_view_groups`, `portal_runners`, `portal_run_groups` and
`portal_approve_groups` replace `portal_readers`, `portal_reader_groups`, `portal_requesters`, `portal_requester_groups`
and `portal_approver_groups`. The old names still work. Setting both names of one list to different values stops the
deploy. Each list must be a list of nonblank strings: a blank entry, `false` or `null` stops the deploy too.

**Access** on the Approvals and Admin pages shows the lists and AD groups that grant your card access.
Open **My access** (`/portal/access`, alias `/portal/my-access`, controlled by `portal_my_access`, default `true`, added in 1.138.0) for a strictly read-only personal access summary across every portal look, light and dark: your verified card CN and AD card-match rules, a live AD cache freshness meter, the 4-step role ladder (`Viewer`, `Runner`, `Approver`, `Admin`) with exact grant trace, visible per-template overrides (`access.json`), capability matrix, an interactive *"Why is something greyed out?"* inspector, and a copyable access request builder addressed to `portal_access_contact`. `POST` requests to `/portal/access` or `/portal/api/access` are refused with HTTP 405. The page never reveals other users' card CNs, LDAP bind credentials, domain controller hostnames, admin group names/counts to non-admins, or hidden templates a limited user may not access. When AD is unread or expired, AD-backed roles show **Not known** (grey), never granted.
A person refused entry sees their card CN, the lists checked, whether AD was read, and the contact in
`portal_access_contact` (default “your portal administrator”). The portal returns HTTP 403 and logs one refusal per person per hour.

Attach **LDAP Bind Account** to **Site portal - deploy** when using groups. The portal reads the configured groups
together every `portal_ad_groups_seconds`. Before the first read, after a failed read, or after the result expires,
only explicitly named card CNs grant entry to a restricted portal.

### Renamed in 1.133.0

| New setting | Old setting |
|---|---|
| `portal_run_groups` | `portal_requester_groups` |
| `portal_runners` | `portal_requesters` |
| `portal_approve_groups` | `portal_approver_groups` |
| `portal_view_groups` | `portal_reader_groups` |
| `portal_viewers` | `portal_readers` |

The deploy uses the new name when set, otherwise the old name. If you set both, their lists must match exactly,
including order. A difference stops the deploy and names both settings.

## Admin page

Open **Admin** at `/portal/admin`. Set the administrator lists in `all.yml`, attach **LDAP Bind Account** when using groups, and run **Site portal - deploy**.

```yaml
portal_admin_groups: ["<admins group>"]
portal_admins: []  # Optional exact card CNs for access during an LDAP outage
```

Either list grants admin access. With both empty, nobody may open the Admin page.

**Template access** lists AAP templates and workflows. Use it to change portal visibility or require a second confirmation before launch. The group lists are read-only. Choose **Edit in Access** to change grants.

| Template status | Meaning |
|---|---|
| Ready | AAP has the required permissions and its current label matches the saved visibility. |
| No Execute | The portal account needs Execute to launch this template. |
| No Approve | The portal account needs Approve to decide a pending approval in this workflow. |
| Label pending | **Show on the portal** differs from the label in AAP. Discovery picks up the actual label on its next refresh. |
| Approval unknown | AAP did not say what one of the workflow's steps is (the card names the node to check). The card is never Ready and the header says *Approval unknown* (1.135.2). |
| Not current - last read … | The last read of AAP failed or is older than the refresh interval. Every card says so instead of Ready - what it shows is what AAP said then; the header says *Disconnected* or *Not current* (1.135.2). |

Use **Export for AAP - set up portal actions** to download the publish and unpublish lists. Review the exact template names and organization, paste the variables into **AAP - set up portal actions**, run in **Check**, then run to apply. The setup job applies the labels and grants Execute and, on published workflows with approval nodes, Approve to `portal_setup_portal_user` (Approve only from this export; a plain `portal_publish_templates` run grants Execute, as before). Unpublishing removes the label. Existing setup exclusions and the discovery checks for runnable templates still apply. Name patterns containing literal wildcards or ambiguous visible names require resolving the name before export. The export
names the templates' organization (`portal_publish_organization`), so the setup job never matches a template of the same name in
another organization; templates in more than one organization cannot be exported together.

**Groups** shows the last AD read, enabled member counts and which grants use each group. **Ansible connection** shows the account, address, read time and inventory counts. **Activity** reads the portal audit log, including the person, time and settings changed.

### Access

In **Admin > Access**, search for a person or AD group with two or more characters, name words in any order, or a ten-digit EDIPI. **Card matched** follows the site's card rules. You can also pick a holder under **With access now** or start from **Who has access**.

- **Templates** · View shows the Actions card and that template's indexed reports. Run and Approve include View. Approve requires a workflow approval step. Column and area boxes affect visible rows only. Locked rights show their source. Change them on the group or in the named settings.
- **Hide on VI & NetApp (1.199.0).** In **Admin > Access**, give **View** and **Hide** to people or groups who manage the shared list. Portal admins have both. The **Hide** tick (`page_ops_hide`) alone gives no access and leaves an open page open. **Pin** and **Sources** are separate rights.
- **Pin on VI & NetApp (1.194.0).** Tick **Pin** for a person or AD group (with expiry like the other page rights) so they can pin, unpin and reorder shared items on **VI & NetApp**. **Pin** needs **View** as well; portal admins always have it; blocked people cannot pin. Ticking **Pin** does **not** lock **VI & NetApp** for everyone else and does not apply to other `/ops` actions (feedback, host actions, groups). People without **Pin** see the pinned items, no pin buttons, and a quiet line naming `portal_access_contact`.
- **Take one page from one person.** Pick their AD account, open **Pages**, clear **View** beside the page and save with a reason. This removes their direct page ticks. If they could still open it, the portal blocks View and Edit for their card only. The block also covers reports and Ask ACT for that page, even when AD is down. Groups and portal admins cannot be blocked.
- **Give the page back.** Tick **View** again. The portal removes the block and adds a tick only if needed. To remove just the block, pick the page in **Who has access?** and choose **Unblock**. Edit includes View. Clearing **Edit** removes a direct tick but leaves group rights in place.
- **Change a page for everyone.** In **Who has access?**, pick a page and choose **Everyone who can use the portal** or **Only chosen people**. Review who keeps access and save with a reason. Blocks stay in place. Portal admins always have access. Demands groups still count. On upgrade, pages with saved name lists, Ticket insights and Demands start restricted. With `portal_page_access_enforce: true`, all start restricted. A saved choice overrides the default.
- **Save** · Review one person or group, enter a reason and optionally expire new ticks after 8 hours, 1 day, 7 days or on a date. **Undo all** clears pending edits. Use **Check a person** for role explanations and **Activity** for the audit log.

New ticks use the scoped list in `/data/portal-grants.json`, bound to the AD objectGUID. Template ticks also check the AAP controller, ID and name. Existing whole-portal grants and deploy policy still apply. Page modes and older name-based grants stay in `/data/access.json`. Back up both files. The YAML export covers only access.json.

**Access list (`/data/access.json`):**

1. Page modes, personal blocks, template settings and legacy name lists live in `/data/access.json` on the named data volume. Each file is replaced atomically. A save that also changes GUID grants writes the grant file first. If the second write fails, check Activity before retrying. Older versions cannot read a file with blocks. Before rolling back, restore the pre-upgrade copies of both files. The older portal cannot enforce personal blocks.
2. If the file is damaged or unreadable, a banner shows and only the default lists in `all.yml` (and an action's own `who` list) apply. The open run default never applies, and saved restrictions from the last good read still hold (if none was read since startup, nothing launches until recovered). A file whose rows differ from its last recorded change is treated as damaged.
3. To back up: copy both `/data/access.json` and `/data/portal-grants.json` (the YAML export button **Export as YAML (.txt)** covers legacy `access.json` only).
4. To restore: copy both `/data/access.json` and `/data/portal-grants.json` back, or re-add the grants in **Admin > Access**. **Import (.txt)** validates legacy `access.json` entries against AAP and refuses template groups or page people that are not already present; a concurrent save requires a fresh preview. Behind an existing reverse proxy, update its generated nginx include to allow imports larger than 64 KiB.
5. One controller per file (normalized `portal_aap_url`). If the portal moves to another controller, saved template settings in this file are dropped on the first read and listed in **Activity**; save them again or restore both `/data` files. A reviewed import is bound to the controller it was previewed for, and runs from another controller are never matched by job number.
6. A saved grant counts only while AAP's template list (refreshed every `portal_discover_seconds`, max 15 minutes old) still matches both the template id and name; deleted or renamed templates are marked **stale** and add nobody. Every launch checks the live name, and saved restrictions (**Ask once more before launch**, placement helper switches) still apply. Pre-1.134.0 runs keep their starter, approver and action rules with no saved grant.

A refused reader receives HTTP 403 with their card CN and the contact in `portal_access_contact` (default
“your portal administrator”). The refusal page explains when AD groups are unavailable. The portal logs one
reader refusal per person per hour.
The refusal also says what the portal knows of AD for that person (1.130.0): whether AD was read (and, if not, a short
reason: bind refused, no DC answered, LDAPS certificate ...), each configured group found yes / no with its member count,
and whether their card matched an AD account (`portal_ad_card_matches`) - yes / no only. Never
member names, the bind account or the domain controllers. The `/api` refusal carries the same as JSON (`ad`). It comes
from the kept AD read; a card not in any group is looked up at most once per person per 5 minutes (none while AD is down).

**How identity headers are protected (1.186.0):**

- **Site portal - deploy** creates a random shared secret once (`site-portal-proxy-secret` podman secret and `site-portal-proxy.inc`), gives it to nginx and the portal app, and keeps it on later deploys.
- Nginx overwrites `X-Portal-Proxy-Secret` on every request via `include .../site-portal-proxy*.inc;` (a pattern, so nginx also starts when the file is missing).
- The portal app trusts `X-SSL-Client-Verify` and `X-SSL-Client-S-DN` only when `X-Portal-Proxy-Secret` matches `PORTAL_PROXY_SECRET`. A wrong secret is always refused (not signed in, one log line with code `SA-PORTAL-PROXY`, never the secret itself).
- A missing secret is refused as soon as nginx has sent it once (`/data/proxy-secret-seen`). Before that the portal works as it did and logs one `SA-PORTAL-PROXY` line: an nginx with the old lines locks nobody out.
- Everyone refused with `SA-PORTAL-PROXY` after an nginx change: put the include back (or run **Site portal - deploy**).
- Local `/healthz` probes keep working without the secret.
- On Way A and Way B installs, one normal **Site portal - deploy** run updates both nginx and the app with no hand steps. On Way C manual installs, copy `nginx-portal-proxy.inc` to `/etc/nginx/site-portal-proxy.inc` without printing its contents, take the new `nginx-portal.conf` lines, then `nginx -t` and reload.

## How it works

```text
browser --TLS + card--> STIG Manager's nginx --/--> STIG Manager (as before)
                               |
                               +--/portal/--> the portal --its token--> AAP's API
                                              (podman)  |
                                                        +--read-only--> reports
                                                        +--each launch--> its log
```

- **One container**, `site-portal-app`, on podman, run by systemd (Quadlet). It joins the **podman network of
  STIG Manager's nginx container** (`portal_network`) and publishes **no port**. Only the containers on that network
  reach it. Keep only STIG Manager's containers on it: anything there could send the two headers below.
- **Who it is** is the card's certificate that nginx verified. nginx sets `X-SSL-Client-Verify` (`SUCCESS`) and
  `X-SSL-Client-S-DN` (the subject) on every request, over anything the browser sent. The person is the subject's
  name (CN): `DOE.JANE.Q.1234567890`. A request without `SUCCESS`, or without a name, is refused.
- **AAP** is asked with the portal's own account and its token. The token is a podman secret on the server. It is not
  in a file, a unit, `podman inspect` or the log, and it never reaches a browser.
- **A report's button** is a plain link to `/portal/actions/<name>?<var>=<value>`. Opening it never starts anything.
  The confirm page's Run sends the values with the page's own token (a CSRF check: the same site, this person, the
  last 8 hours).

## Set it up

**Step 100** of the to-do list. Six steps. Steps 1 and 2 only look or make an account; step 4 is the job; step 5 is
the one change to STIG Manager's nginx, by hand.

### 1. Look at STIG Manager's nginx

On the STIG Manager server (`sudo` throughout: STIG Manager's containers are root's):

```bash
sudo podman ps --format "{{.Names}}  {{.Networks}}  {{.Ports}}"
```

Note the **nginx container's name** (the one with `443` in its ports) and its **network**. Check the network has DNS:

```bash
sudo podman network inspect <the network> --format "{{.DNSEnabled}}"      # must say: true
```

`false`, or the network is `podman` or `host`: stop here. The portal needs a network with DNS; ask before changing
STIG Manager's.

Find the nginx config file with STIG Manager's `server { ... }` block:

```bash
sudo podman inspect <nginx> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'
```

Its `server` block must have `ssl_client_certificate` (the DoD CAs) and **`ssl_verify_client on`** or
**`optional`**. Without them nginx checks no card, and the portal refuses everyone.

Note the folder the report jobs write to on this server (`report_web_dest`'s folder, e.g. the one STIG Manager's
nginx serves `/reports/` from). That is `portal_reports_dir`.

### 2. The portal's AAP account

The portal launches and approves as one AAP account of its own. Make it once, as an AAP administrator:

1. **Access Management > Users > Create user:** `svc_site_portal`, a normal user (not an administrator).
2. On each workflow and job template the actions name: **User and Team Access > Add roles:** the account,
   **Execute**. On each workflow with an approval node, also **Approve**. *AAP - set up portal actions* (step 102)
   gives these two for the templates and workflows it makes: then skip this item for them. It never gives the
   **Read** of item 3.
3. On the inventory `portal_inventory` (the hosts a person may pick): **Read**.
   For *Pick a host, then a finding*: also **Auditor** on the organization of the report job templates (*Access Management >
   Organizations > the organization > Access > Add > the account > Auditor*). It reads; it cannot change anything. The
   job *AAP - set up portal actions* gives it with `portal_setup_portal_auditor: true` (default false).
4. Log in as the account, then **its user menu > User details > Tokens > Create token**, scope **Write**. Copy the
   token: AAP shows it once.
5. **Credentials > Create credential**, type **Red Hat Ansible Automation Platform**: AAP's address, the account's
   user name, and the token in the token field (no password).

Each listed template must take what the portal sends. On each one, tick **Prompt on launch** for **Variables** (or
give its survey a question for each of the action's vars and `portal_requested_by`). With `limit_from`, also tick
**Prompt on launch** for **Limit**. The deploy says which action AAP would not take, and why.

### 3. The server, in the inventory

It is the STIG Manager server. It needs to reach AAP on 443. Put it in your inventory in the group `site_portal`
(or give the job `target: <its name>`). Its podman must be 4.4 or later (RHEL 9.2+ / 8.8+).

### 4. The job template

*Templates > Create template > Create job template*:

- **Name:** `Site portal - deploy`
- **Inventory:** the one with the server. **Limit:** the server.
- **Playbook:** `playbooks/site_portal_deploy.yml`
- **Credentials:** Machine (ssh and sudo on the server), the Red Hat Ansible Automation Platform credential of step 2;
  Container registry login (hosts) when the image needs a login to pull.
- **Prompt on launch:** tick it next to **Job type**.
- **Variables:** copy [`aap/extra_vars/site_portal_deploy.yml`](../aap/extra_vars/site_portal_deploy.yml) and set
  at least:

```yaml
portal_network: stigman                      # step 1: the network of STIG Manager's nginx container
portal_image: hub.yoursite.mil/site-ee-all:1
portal_reports_dir: /srv/reports             # step 1: the folder the report jobs write to
portal_inventory: Site hosts                 # step 2: the inventory a person's host must be in
portal_approvers: [DOE.JANE.Q.1234567890]    # who may approve or deny here
portal_public_url: https://stigman.yoursite.mil/portal/
```

Launch it with Job type **Check** first. It lists what it would write - only `/etc/site-portal`, the `site-portal-*`
unit files and the secret - and writes, starts and makes nothing. Then **Run**.

Success looks like this at the end of the job:

```text
The site portal is up on the podman network stigman. AAP: answered (the account svc_site_portal).
Actions and their state in AAP: act_triage - ok; ckl_import - ok; stig_recheck - ok.
```

An action that is not `ok` says why (*Workflow ... is not there*, *... does not take extra variables*). The portal
runs without it; that action's page says *Off*. The actions show Off until step 101 or step 102 is done; run the
deploy again after it. Its last task shows **the lines to add to nginx** (also in
`/etc/site-portal/nginx-portal.conf` on the server).

Since 1.68.1 the deploy also writes `/etc/site-portal/nginx-stigman-links.conf`: optional lines for STIG scorecard links
that open the review in STIG Manager. They are not part of step 5. To use them, see [CKL_IMPORT.md](CKL_IMPORT.md),
*Links that open the review*.

**After an update of this repository**, run the template again. It copies the service and restarts it only if
something changed. nginx's lines stay as they are.

### 5. Add /portal/ to your nginx

Once, by hand, on the STIG Manager server, with the file and the container name from step 1:

1. **Keep a copy:** `sudo cp <the file> <the file>.before-portal`
2. **Read the lines in** from `/etc/site-portal/nginx-portal.conf`, **inside** STIG Manager's `server { ... }` block,
   just **above** its `location / {`. In vim: `:set backupcopy=yes`, the cursor on the line above, then
   `:r /etc/site-portal/nginx-portal.conf`. With nano: `sudo nano <the file>`, then Ctrl+R and the path.
3. **Check the container sees them** - this must print `1`:
   `sudo podman exec <nginx> grep -c 'location /portal/' <that file>`, with the file step 1 found, as the container
   sees it (the right-hand side of its `->` line). A `0`: the editor saved a new file; put the copy back and edit
   again in place.
4. **Test it:** `sudo podman exec <nginx> nginx -t` must say *syntax is ok* and *test is successful*. Anything else:
   put the copy back, and nothing has changed.
5. **Load it:** `sudo podman exec <nginx> nginx -s reload`. STIG Manager keeps working, and its sessions too.

The lines are two `location` blocks. They look like this (use the file's: its `resolver` is your network's address):

```nginx
location = /portal {
    absolute_redirect off;
    return 301 /portal/;
}
location /portal/ {
    resolver 192.0.2.1 valid=30s ipv6=off;   # the podman network stigman's DNS
    set $site_portal_app http://site-portal-app:8080;
    rewrite ^/portal/(.*)$ /$1 break;
    proxy_pass $site_portal_app;
    proxy_http_version 1.1;
    proxy_set_header Host                $http_host;
    proxy_set_header X-Real-IP           $remote_addr;
    proxy_set_header X-Forwarded-Proto   https;
    proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
    proxy_set_header X-SSL-Client-S-DN   $ssl_client_s_dn;
    proxy_read_timeout 60s;
    client_max_body_size 64k;
}
```

**If STIG Manager's nginx file is written by a job** (*STIG Manager - deploy* writes it on each run), that run takes
the lines out again. Read them in again after it.

### 6. Try it

1. Open `https://stigman.yoursite.mil/portal/` with your card. The header shows your name from the card.
2. **Reports:** the report website's index.
3. **Actions:** the actions you may run. Open one: its confirm page lists what will run, where, and whether an
   approval follows.
4. Press **Run**. The job's page opens and follows it to the end.
5. An approver opens **Approvals** and decides; the workflow goes on in AAP.

STIG Manager, at `/`, is as it was.

## The actions file

Each action is an entry in `roles/site_portal_stack/files/actions.yml`. The setting `portal_actions` (a dict of the
same shape) replaces the whole file.

```yaml
actions:
  act_triage:                                   # its name: lower case letters, digits and _
    title: Ask ACT about this finding
    aap: {type: workflow, name: "ACT - triage finding"}     # or type: job (a job template), by its name in AAP
    vars:                                       # each key is the extra var's name
      target: {kind: inventory_host, label: Host}
      report_job: {kind: text, max: 12, pattern: '[0-9]{1,12}'}
      finding_id: {kind: text, max: 120, pattern: '(fapolicyd|eventlog):[A-Za-z0-9_.:-]{1,100}'}
    limit_from: target                          # optional: the launch's limit
    approval: false                             # shown on the page; the workflow's approval node holds it
    area: ACT                                   # optional: the group of the Actions page (left out: Other)
    summary: ACT reads one finding and drafts the next step.   # optional: the card's one line
    who: any                                    # optional: any, or a list of CNs; left out = portal_runners
```

| A var's kind | Its rule |
|---|---|
| `inventory_host` | a host of the AAP inventory `portal_inventory`, by its exact name (letters, digits, `.`, `-` and `_`) |
| `choice` | one of `values` (a list); `default` when none is sent |
| `text` | at most `max` characters (4000 when not set, 20000 at most); with `pattern`, the whole value must match it (a regular expression) |

`area` (up to 40 characters) is the group an action sits in on the Actions page, and `summary` (up to 160) is the one line
under its title. The page has one section per platform, in this order: *Linux*, *Windows*, *Active Directory*, *VMware*, *Horizon*,
*NetApp*, *Network*, *STIG*, *Certificates*, *Tickets & incidents*, *ACT*, *Admin*; any other area follows by name, and an action
with none sits in *Other*, last. This version's actions use *Linux*, *STIG*, *Tickets & incidents* and *ACT*.

`multi_host: true` (optional, with `limit_from`) makes a group or several hosts ONE job; see *One job for a group*.

Each var may also have `label` (the confirm page's name for it), `required` (default true) and `default`.

The deploy checks the file with the same rules as the portal, and stops on a wrong entry before it changes anything:
*The actions are not right - nothing was changed: action x: title is required*. The portal checks it again when it
starts.

**A report's link** to an action: `<the portal>/actions/<name>?<var>=<value>&...`, e.g.
`https://stigman.yoursite.mil/portal/actions/act_triage?finding_id=eventlog%3Adisk-errors&report_job=907&target=web01.yoursite.mil`.
The values are URL-encoded. A value that fails its rule shows its reason on the confirm page, so the person can
correct it; Run checks everything again.

## The actions in this version

An action is one thing a person may launch from the portal: a job or workflow in AAP, with the values it asks for.
The portal shows a confirm page with those values. Nothing runs until the person presses **Run** there.

The actions are in `roles/site_portal_stack/files/actions.yml`. The setting `portal_actions` (the same shape)
replaces the file.

| Action | Launches in AAP | Values | Approval |
|---|---|---|---|
| `stig_recheck` | workflow 45 *STIG - recheck one host* | `target`: a host (also the Limit) | no |
| `ckl_import` | workflow 40 *Checklists imported into STIG Manager* | `stigman_ckl_import_mode`: `import`, `import and scorecard` or `scorecard` | yes, its approval node |
| `act_triage` | workflow 44 *ACT - triage finding* | `target`: a host (also the Limit); `report_job`: an AAP job id; `finding_id`: a finding's id | no |
| `disk_cleanup` | workflow 49 *Disk - clean up (approved)* | `target`, `report_job`, `finding_id` (a `disk_full` finding) | yes |
| `service_restart` | workflow 50 *Service - restart* | `target`, `report_job`, `finding_id` (a `service_down` finding) | yes |
| `fapolicyd_allow` | workflow 51 *fapolicyd - allow this* | `target`, `report_job`, `finding_id` (a `fapolicyd_deny` finding) | yes |
| `disk_space_request` | job template *Disk - space request* | `target`, `report_job`, `finding_id` (a `disk_full` finding) | no |
| `open_ticket` | job template *Site portal - open ticket* | `target`, `report_job`, `finding_id` (any finding) | no |
| `vm_resize` | workflow 55 *VM - resize (approved)* | built from VI & NetApp › Right-sizing (`vm_resize_request`, no raw JSON form) | yes |

- **Kinds of value:** `inventory_host` (a host of `portal_inventory`), `choice` (one of `values`) and `text` (`max`
  characters, and `pattern`: the whole value must match).
- **Who asked:** the portal adds `portal_requested_by`, the person's certificate name. VM resize records it in
  `vm_resize_plan.requested_by`. Other jobs print it and keep it in the `portal_request` artifact. ACT also includes it in its report.
- **No braces:** a value may not hold `{{`, `{%` or `{#` (nor a look-alike of them). AAP would run them as a template.
- **ACT gets a reference, never text.** `act_triage` sends the job that reported the finding, the host and the
  finding's id. The workflow reads the finding back from that job's artifact `site_findings` (`roles/finding_ref`), so a finding cannot be made up.

### Each job checks the values again

The portal checks the values, and the job checks them again (`roles/portal_request`):

- a host is in the job's inventory, and is the job's Limit;
- a choice is one of its values;
- a text is not too long, and is in its form;
- no value holds a template.

A value that fails stops the job before it reads or changes anything. The job's output says which value and why.
Launched from AAP without the portal (no `portal_requested_by`), the STIG recheck and the checklist import run as
before. *ACT - triage finding* checks its values every time.

### The report buttons

Set `report_portal_url` (in `all.yml`) to the portal's address with `/portal`, e.g.
`https://stigman.yoursite.mil/portal`. The report website's pages then get the portal's buttons:

| Page | Button | Where |
|---|---|---|
| Health check, Windows health check | the buttons of each finding's kind (**Ask ACT** ...) | the *Actions* column of *Findings*: two, the rest under **More** |
| fapolicyd, STIG drift, STIG compliance scorecard | the buttons of each finding's kind | a section of their own, *What you can do from here* |
| STIG drift report (Linux, Windows) | **Recheck** | each host's name in *Every host* is the link (the table has no room for a column) |
| STIG compliance scorecard | **Recheck** | each row of *Fixed on the host, still Open* |
| STIG compliance scorecard | **Import checklists** | above *By collection* |

- A button is a plain link: it opens the portal's confirm page in a new tab, with the values filled in.
- The pages need no new script, so the strict content security policy is unchanged.
- Only the website's copy has the buttons. The emails do not.
- A finding's buttons need the report's AAP job: a report made outside AAP has none (*From a finding to a fix*).
- `report_portal_url: ""` (the default): no buttons, the pages exactly as before.

## From a finding to a fix

A report shows a finding. Its button opens the portal. The fix job runs, and the portal shows what came of it.

```text
report job --site_findings--> report page --button--> confirm page --Run--> AAP
    ^                                                                      |
    +---- finding_ref reads it back: report_job + finding_id (a reference) +
                                                                           |
                                    the fix, then portal_result ---> the job page:
                                                                     Fixed / Still there
```

1. **The report job keeps its findings.** The health checks (Linux, Windows), fapolicyd, STIG drift and the checklist
   import keep each finding as the job artifact `site_findings`. Each has an id that stays the same from run to run:
   `<kind>:<host>:<key>`, for example `disk_full:web01.yoursite.mil:/var`. It also has the numbers a fix needs.
2. **The report page offers the buttons.** Each finding gets the buttons of the actions whose `kinds` match it (two at
   most, the rest under **More**). A report whose tables have no room gets one section of its own, *What you can do
   from here*.
3. **The button sends a reference.** The link carries the report job's number, the finding's id and the host. It never
   carries the finding's values, and it never starts anything.
4. **The fix reads the finding back.** Its first step, `finding_ref`, reads the finding from the report job through
   AAP's API. It stops the job before anything is touched when the finding is not in that job, is another host's, or is
   of a kind the job does not fix. So a finding cannot be made up on the way.
   - **Only a report job counts.** The job must run one of the reports' playbooks (`finding_ref_report_playbooks`: the
     health checks, troubleshoot, the disk space report, fapolicyd, the STIG drift reports, the checklist import, the
     service watch; `finding_ref_report_playbooks_extra` adds one of your own).
   - It must have finished, at most `finding_ref_max_age_days` (14) ago. A check that found something ends *failed*, on
     purpose: that counts. One that ended in an error or was canceled does not.
   - A finding in any other job is refused, whatever its name.
5. **Not twice.** While a run of the same action for the same finding (on the same host) is running, the confirm page
   links to it and **Run** stays off. A second launch is refused, also when both are sent at the same moment. A launch
   refused this way, or because the action is off, uses no place in `portal_launches_per_hour`.
6. **The result.** Each fix ends with `portal_result`. The job page shows **Fixed**, **Still there** or **Not checked**
   at the top, with what it found before and after.

| Kind | From | What its data holds |
|---|---|---|
| `disk_full` | health check (Linux, Windows) | mount (or drive), percent used, the limits, size and free (Linux) |
| `disk_inodes` | health check (Linux) | mount, percent of inodes used |
| `service_down` | health check (Linux, Windows) | service, state (failed, down, stopped, missing) |
| `fapolicyd_deny` | fapolicyd job, health check | program, file, how often (the fapolicyd job: rule, permission) |
| `stig_rule_fail` | STIG drift | rule, STIG id, CAT, title, STIG, collection, asset, group |
| `stig_fixed_open` | STIG drift, checklist import | rule, CAT, title, collection, asset |
| `stig_no_asset` | STIG drift, checklist import | collection, asset, STIG, why |
| any other | health check | none: the check's own kind (`eventlog`, `cert`, `mount_full` ...) |

**Caps.** A host keeps at most `site_findings_max_per_kind` (50) findings of one kind, the worst first. The job
artifact `site_findings_capped` says how many were left out. `site_findings_artifact: false` keeps none (then no
button can work).

**An action that fixes a finding** takes `target`, `report_job` and `finding_id`, never other values. In
`actions.yml` it has `kinds` (the buttons), and optionally `button` (the short label) and `when` (only on findings whose
data match, for example `when: {cat: ["CAT II", "CAT III"]}`).

**An action that only reads** (*Ask ACT*, the STIG recheck) has `fixes: false` in `actions.yml`. Its job page always
says **Not checked** and "This action only reads: it changed nothing", whatever the job reports. Its playbook's
`portal_result` refuses Fixed too: `portal_result_read_only: true`.

## AAP workflows

Step 101 sets these up, after step 100 (the portal itself).

### The workflows

| Workflow | Its steps | Prompt on launch |
|---|---|---|
| 44 *ACT - triage finding* | *Triage - Windows target check* selects Windows triage on success and Linux triage on failure | Variables, Limit |
| 45 *STIG - recheck one host* | *STIG recheck*, then (**Run always**) *Windows STIG recheck* | Variables, Limit |
| 40 *Checklists imported into STIG Manager* | as it is | Variables |
| 49 *Disk - clean up (approved)* | *Disk - plan a clean up*, the gate, the approval, *Disk - clean up one mount* | Variables, Limit |
| 50 *Service - restart* | *Service - look* (Linux, then Windows), the gate, the approval, *Service - restart* (Linux, then Windows) | Variables, Limit |
| 51 *fapolicyd - allow this* | *fapolicyd - allow this: check*, the gate, the approval, *fapolicyd - allow this: approved* | Variables, Limit |

Each step template needs the same **Prompt on launch** as its workflow. Drawings and details:
[WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#44-act---triage-finding-on-demand-from-the-site-portal).

### ACT - triage finding

1. The job reads the finding from the reporting job (the *Red Hat Ansible Automation Platform* credential).
2. It reads more on the host, read only:
   - Linux: the finding's own look command, `systemctl status fapolicyd`, today's `ausearch -m FANOTIFY`;
   - Windows: the finding's own look command, the last day's critical and error events.
3. ACT reads it all on the AAP side (evidence mode): it runs no command and changes nothing.
4. ACT's answer (likely cause, fix, confidence) is in the job output, the artifact `act_triage_finding` and the
   report (emailed with `report_email_to`, published with `report_web_dest`).

A fix ACT proposes is never applied here. It stays a separate job, with its own approval.

**The next step** (1.67.0): ACT is shown the portal's actions that fit this finding: its kind, and the action's
`when`. It may name one as `next_action`. The job keeps the name only if it is one of those, in the artifact
`act_triage_finding.next_action`. The portal's job page then shows that action's button. Pressing it opens the usual
confirm page.

Settings: `portal_triage_os`, `portal_triage_hint`, `portal_triage_command_timeout`, `portal_triage_max_chars`,
`portal_triage_report_chars`, `portal_triage_act_model_timeout` ([VARIABLES_REFERENCE.md](VARIABLES_REFERENCE.md)).

### The portal's AAP account

The portal launches as one AAP account (step 100 makes it). Give it only this:

| On | Role |
|---|---|
| Workflows 44, 45 and 40 (and every workflow of `workflows.yml` an action launches) | **Execute** |
| Workflow 40 (its approval node) | **Approve** |
| Inventory used by a published template | **Read**, if the account lacks it |

Step 102 gives the workflow roles. Give the account inventory **Read** in AAP when setup reports a hidden card.

### AAP's setting for templates in extra variables

AAP's job setting `ALLOW_JINJA_IN_EXTRA_VARS` (*When can extra variables contain Jinja templates?*, in the job
settings) must stay **Only On Template Definitions** (AAP's default) or **Never**. Then AAP marks the values a launch
sends as data, never a template. Never set it to **Always**: a value could then run code on the execution node. Part
A's deploy warns when it is **Always**.

## Setting it up in AAP

**Step 102.** The job **AAP - set up portal actions** (`playbooks/aap_portal_setup.yml`) makes the job templates and
workflows the actions launch, from `roles/site_portal_stack/files/workflows.yml`. It also gives the portal's AAP account
**Execute** on them, and **Approve** on the workflows with an approval node. Nothing more.

- **It never deletes** a template or a workflow.
- **A hand edit is kept.** Run saves `aap_setup_fingerprints` under keys of the form
  `<organization ID>/template/<name>` and `<organization ID>/workflow/<name>`. Entries for other organizations
  carry forward. Setup searches all earlier successful Run jobs of this template for the latest map, with its own
  CA and credential settings. A changed fingerprint is listed as *CHANGED BY HAND*. An existing object without a
  fingerprint in its organization is listed as *NOT MADE BY THIS JOB*. Set `portal_setup_overwrite: true` to take
  it over. An unreadable history page or job detail stops setup before any writes. A recovered map carries forward
  unchanged. Check publishes no map.
- **Upgrading from an older release.** When the managed fields still match their old fingerprint, Check says
  *would remove the old fingerprint text* and Run takes it off the description. A hand-edited object is left alone.
- **Check first.** With Job type **Check** it only reads, and lists field by field what it would change.
- **Hidden cards.** In Check and Run, **AAP - set up portal actions** warns for each `portal_publish_templates` match
  whose inventory `portal_setup_portal_user` cannot read. **AAP - set up job templates** checks
  `aap_templates_inventory_windows` once, using the same account. If that job's variables omit
  `portal_setup_portal_user`, set `aap_templates_portal_user` to the portal's AAP username there.
  Give the account **Read** on the named inventory in its owning organization. Both checks only report access.
- **The gate.** A workflow with an approval gets the step *Workflow gate - has a plan* between its check and the
  approval. Only a check that handed on a plan reaches the approval; one that failed on an error ends there.
  [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#the-gate-the-approval-only-when-the-check-has-a-plan-1670).
  **Step 103:** the job *AAP - add workflow gates* puts the same gate into the workflows you built by hand.

1. **Templates > Create template > Create job template:** `AAP - set up portal actions`, playbook
   `playbooks/aap_portal_setup.yml`, any inventory, the credential **Red Hat Ansible Automation Platform** of an AAP
   user with **Admin** on the organization. No Limit. Tick **Prompt on launch** next to **Job type**: step 3 launches
   it as Check.
2. **Variables:** copy `aap/extra_vars/aap_portal_setup.yml` and set at least:

```yaml
portal_setup_project: Site automation              # your site-automation project in AAP
portal_setup_inventories: {default: Site hosts, windows: Windows hosts}
portal_setup_credentials:                           # the AAP credential of each kind workflows.yml names
  machine: Linux machine
  machine_windows: Windows machine
  aap: AAP reader
  act_model_key: ACT model key
  stigman_api: STIG Manager API
  stigman_api_writer: STIG Manager API - writer
  windows_share: Checklist share
portal_setup_portal_user: svc_site_portal           # the portal's account (step 2 of "Set it up")
```

3. Launch it with Job type **Check**. Read the list: *would be made*, *would be changed*, *skipped* (a credential kind
   not named), *CHANGED BY HAND*.
4. Launch it with Job type **Run**. Success looks like this at its end: each template and workflow *made* or *as it
   should be*, each grant *made*.
5. Run it again after each update of this repository: a second run with nothing new changes nothing.

**Schedules (optional).** `portal_setup_schedules` adds a schedule to a template or workflow of `workflows.yml`, for
example the checklist import every 15 minutes:

```yaml
portal_setup_schedules:
  - {name: Checklists every 15 minutes, target: Checklists imported into STIG Manager, every_minutes: 15}
```

**The STIG scorecard (1.68.1).** The same job makes the weekly scorecard, so nobody sets it up by hand:

- **A job template** (`portal_setup_scorecard_template`): *STIG - weekly scorecard* is *STIG Manager - import checklists -
  check* copied, with `stigman_ckl_import_mode: scorecard`. It is made when that template is in AAP.
- **Its schedule** (`portal_setup_scorecard_schedule`): `weekly Mon 06:00` by default, in `report_time_zone`. Use
  `daily 06:00` for every day, `""` for none.
- **Workflow 40's check template** gets `stigman_ckl_import_mode: import` (`portal_setup_split_scorecard: true`) when
  setup owns the template and its mode is unset or `import and scorecard`. A hand-edited or unowned source keeps all its Variables.
- **Check** lists what it would make. A template or a schedule that is there is left as it is, so a time you changed
  stays. [CKL_IMPORT.md](CKL_IMPORT.md#turning-it-on).

## STIG actions

Three actions fix what the STIG reports find. Each takes the finding by reference (the report's AAP job, the
finding's id, the host), each waits for a person's approval, and each ends with **Fixed**, **Still there** or **Not
checked** on the portal's job page.

Each approval sits behind *Workflow gate - has a plan* ([WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md)). A
check that failed for another reason never reaches the approval. In workflow 47 a second gate stands before the update:
a recheck that failed for another reason writes nothing.

| Button | Finding | Workflow | What it does |
|---|---|---|---|
| **Update STIG Manager** | the drift report's *passes now, still Open* (`stig_fixed_open`) | 46 | Rechecks that rule, then writes its review after the approval |
| **Fix rule** | one failed rule, CAT II or III (`stig_rule_fail`) | 47 | ACT proposes the commands; after the approval they run, the rule is rechecked, its review written if it passes |
| **Create asset** | the scorecard's host not in STIG Manager (`stig_no_asset`) | 48 | Scans the host in full; after the approval the asset is created with the scan's answers |

### Fix one rule (workflow 47)

1. **The check** (read only). The job reads the rule's check and fix text from STIG Manager. ACT then confirms the
   host's state with read-only commands and proposes the exact commands, and how to verify them. Every change is
   refused here. The job fails on purpose: *NEEDS APPROVAL*, with the commands.
2. **The approval.** Read the check job's output: the rule, ACT's reasoning and the commands.
3. **The fix.** Exactly those commands run on the host, in order, with no model. The job stops at the first one that
   fails. Then the rule alone is rechecked, and its review is written to STIG Manager: Not a Finding if it passes
   now; still failing, Open again with today's date and the scan's detail (1.69.1, `check_stig_update_refresh`). A
   protected review is never written: attachments, RA / POA&M words, Accepted when
   `check_stig_update_overwrite_accepted` is false ([STIG_DRIFT.md](STIG_DRIFT.md)) - the job page says why.
   Only that rule's review: a scan that answers more rules (Evaluate-STIG run in full) adds no other review. A host
   whose asset is gone from STIG Manager is not rechecked here (the job says so), and no asset is made, also with
   `check_stig_update_create_assets` on.

No proposal, and the job says why, for:

- a CAT I rule (`portal_stig_fix_cats`, CAT II and III). A CAT I finding has no button;
- a rule about accounts, authentication, PAM, sudo, SSH logins, crypto and FIPS, audit configuration, SELinux's mode
  or the firewall's default policy (`portal_stig_fix_never`). The commands ACT proposes are checked against the same
  list, and against the apply-time guard;
- a rule whose fix text says to restart the system;
- a Windows server: this action is for Linux hosts only.

**Dry run:** give the fix template **Job type** Check on the workflow's node. It lists the approved commands and
changes nothing.

### Update STIG Manager (workflow 46) and Create asset (workflow 48)

Workflow 37's path for one finding:

1. The recheck of that rule. For a new asset, the host is scanned in full.
2. The approval.
3. *STIG Manager - update* writes it.

Workflow 46 takes Linux and Windows hosts. Workflow 48 is for Linux hosts, as `check_stig_update_create_assets` is.

## Approvals

`/portal/approvals` lists **every** pending workflow approval in AAP that the portal's account can see, whoever started the run (the portal, a schedule, a person in AAP);
one that has timed out is left out. Each shows the workflow, who or what started it, the approval's name and description, the time left before it times out,
the check's plan (*What it will change*, below) and the report the steps before it left (a job artifact `site_report_url`) as a button: **Open the full report**.

- **Approve** and **Deny** are available to people on the approve lists (`portal_approvers`, `portal_approve_groups`)
  or in the workflow’s own approve groups. The portal account also needs the **Approve** role on that approval. The buttons ask once more, in place
  (*Sure? Yes, approve / Back*).
  - A decision AAP refuses (1.110.0) shows its message. Decided already, timed out or not allowed: the list is read
    again after 3 seconds. Anything else: **Approve** and **Deny** are back, to try again. The list keeps updating.
- **Everyone else sees why, in words to act on**, with the setting's name:
  - *You are not on the list of people who may approve this workflow* (`portal_approvers`, `portal_approve_groups`).
  - *You started this run* - someone else must approve or deny it (`portal_allow_self_approval`).
  - *The portal's account has no Approve role on this workflow* - give it Approve in AAP, or decide there.
- **The header badge.** *Approvals* shows how many are waiting for you to decide here; *Jobs* shows how many of your jobs run. Both update every 10 seconds while the page is open.
  A new one for you to decide brings a toast: *Approval waiting: the workflow*, with a link to its job page.
  - Once per approval in a browser session; none for the job page that is open, none on the Approvals page.
  - Two at a time (*+N more*); one closes after 8 seconds, and waits while the pointer or the keyboard is on it.
  - Never over the page's main column: 1500 px and wider in a gutter on the right; the Jobs page over its job list;
    other pages under the heading; 900 px and narrower at the bottom, in the middle.
- **Not your own run.** An approver who started a run - through the portal, or in AAP under an AAP user whose name is the
  card's CN - does not get Approve and Deny for it. The portal refuses such a decision and logs it.
  `portal_allow_self_approval: true` allows it.
- **AAP records the decision as the portal's own account.** The portal's log keeps who decided: the name on the
  card, the decision and the time. The page says so.
- **At 900 px and narrower** each approval is a card: its name and who started it, the run and its plan, the time, the decision.
- AAP's own approval page works as before.

- **Who can approve** (1.120.0): one line under the heading - *AAP-Approvers (AD), 6 people · 1 named in
  `portal_approvers`*, and when AD was last read. When AD cannot be read: *AD not read - only people on the named list can approve*, with the reason and when it is tried again.

### Access from AD groups (1.120.0)

AD groups and card names can grant view, run, approve and admin access separately (admin grants the Admin page and view access only, not permission to run actions). Each person still needs a verified card.

```yaml
portal_approve_groups: [AAP-Approvers]           # a group's name (cn or sAMAccountName) or its DN
portal_run_groups: []                            # the same for who may run the actions
```

- **Who counts.** The members of a group, also through groups inside it (nested, LDAP_MATCHING_RULE_IN_CHAIN). A disabled
  account never counts. The named lists (`portal_viewers`, `portal_approvers`, `portal_runners`, `portal_admins`) count as well.
- **A card and its AD account (1.133.0).** The card's CN ends in the EDIPI (*LAST.FIRST.MI.1234567890*). The portal
  finds the person's ONE AD account by `portal_ad_card_matches`, a closed list of five forms. Default: `{edipi}@mil`
  (userPrincipalName, as 1.132.0); add others with `portal_ad_card_matches`:

  | Attribute | Form | Example |
  |---|---|---|
  | `userPrincipalName` | `{edipi}@mil` | `1234567890@mil` |
  | `userPrincipalName` | `{edipi}{digits6}@mil` | `1234567890123456@mil` (16 digits) |
  | `sAMAccountName` | `{edipi}.ctr` | `1234567890.ctr` |
  | `sAMAccountName` | `{edipi}.civ` | `1234567890.civ` |
  | `sAMAccountName` | `{edipi}.mil` | the ten digits, then `.mil` |

  Only `userPrincipalName` `{edipi}@mil` is on when nothing is set. Any other form, attribute (`altSecurityIdentities`,
  `employeeID` ...), `*` or `?` stops the deploy. The 1.132.0 settings `portal_ad_card_attribute` /
  `portal_ad_card_match` still work as they did: set either one (or both) and the portal uses exactly ONE rule - that
  attribute (`userPrincipalName` when left out) with that form (`{edipi}@mil` when left out). It must be one of the five, and cannot be
  set together with the list. Set to `false`, `null` or blank, either stops the deploy: remove the line instead. Values are compared in ASCII lower case only.
- **The card's name.** Only a card whose CN has the shape LAST.FIRST.EDIPI with up to three more name parts between (a middle name, a generation such as JR) is looked up in
  AD. A certificate with two CNs is refused.
- **One card, one account.** When `portal_ldap_user_base` (and legacy `portal_ldap_base`) is empty, the account is looked up
  over the whole domain (its root); when `portal_ldap_user_base` is set (one base DN or a list of base DNs, 1.145.0), each
  user base is searched strictly (referral-free subtree) and merged while group lookups and member reads stay under
  `portal_ldap_group_base` (domain root when empty). Both `userPrincipalName` and `sAMAccountName` are read for every candidate whatever forms the site kept.
  No group counts for the card when: no enabled account matches; more than one does (a separate `.adm` account with a matching
  value, two 16-digit UPNs, or matching accounts found in two bases); a returned account cannot be fully read - both
  `userPrincipalName` and `sAMAccountName` must come back, in every row of it (it may be the card's); the search did not end
  cleanly (every page, to the end) or returned a reference to another server (the log and **My access** name the unfollowed
  referral host and DN); or the account's values name
  another EDIPI under any of the five forms. A group membership counts only for that account's DN and objectGUID.
  One card is looked up at a time, and decided on the group read taken right after its lookup. Lookups are kept per
  person for 5 minutes, dropped at every group read, and never used with a group read that began after them.
- **One domain only.** The lookup searches the domain of the DC that answers (its `defaultNamingContext`, else
  `portal_ldap_domain`). Other domains of a forest are never searched: list DCs of the one domain only. The deploy's
  summary names the base searched.
- **How often.** One read of all the groups every 5 minutes (`portal_ad_groups_seconds`), kept by the portal. After a
  failed read it tries again in a minute.
- **AD down: the named lists only.** When AD cannot be read, or before the first read, nobody counts as a group member. Only
  `portal_viewers`, `portal_approvers`, `portal_runners` and `portal_admins` count for restricted roles. The Approvals page says so, and so does the portal's log
  (`ad-groups` events). It never falls open: with `portal_run_groups` set, an empty `portal_runners` means nobody,
  not everyone.
- **`portal_allow_self_approval`** is unchanged. A new card of the same person (the same EDIPI under a new name) is the same
  person: they never approve their own run.
- **A group's name in two places.** When two groups have the name, neither counts and the page says so: give its DN.
- **Not counted:** members only through their primary group (`primaryGroupID`, e.g. *Domain Users*) - use a group they are
  members of. A member whose `userAccountControl` cannot be read is not counted either.
- **A read older than the interval and two retries** counts for nobody.
- **A wrong password** stops all portal LDAP binds after one refusal. Group reads and card lookups
  share the hold. A changed login takes effect when the refresh job restarts the portal.
  See [Troubleshooting](#troubleshooting).

**The login: the "LDAP Bind Account" credential.** Attach it to the portal deploy's job template. A plain domain user
with nothing granted, that can read EVERY user object in the domain (its `userPrincipalName`, `sAMAccountName`,
`userAccountControl`, `objectGUID`). A domain user can by default; if your site hides OUs from ordinary users, the
portal cannot see a second account there and may take a card's account as the only one.
- **The microsoft.ad pair works as it is.** By default the deploy reads the environment pair `MICROSOFT_AD_LDAP_USERNAME`
  and `MICROSOFT_AD_LDAP_PASSWORD`. The repository's type sets that pair: `aap/credential_types/ldap_bind_account.yml`.
- **A site's own type with other names.** Name them in `portal_ldap_vars`. Each name is an environment variable or an extra
  variable:
  ```yaml
  portal_ldap_vars: {user: SITE_LDAP_USER, password: SITE_LDAP_PASSWORD}
  ```
  A type's names are in AAP under **Credential Types > the type > Injector configuration**.
- **The user name** is passed as given: a UPN (`svc_aap_adreader@corp.example.mil`), `DOMAIN\user` or a DN.
- **Where the password goes.** The deploy hands the login to the portal as a podman secret (`site-portal-ldap`). It is never
  in a settings file, a unit or the logs.

**Where AD is read.**
- **The DCs:** `portal_ldap_server` (one or more, comma-separated). Empty: the inventory's DCs (`win_dc`, else
  `domain_controllers`, as the AD report finds them). Else the DCs of `portal_ldap_domain` (default `ad_reader_domain`)
  from DNS.
- **The connection:** LDAPS (636) first. StartTLS on 389 only with `portal_ldap_starttls: true`. Never a bind in clear.
  Set `portal_ldap_global_catalog: true` (1.145.0) to query the Global Catalog instead: LDAPS on `3269` first, or StartTLS on
  `3268` when `portal_ldap_starttls: true` (still never plain).
- **The certificate:** the DC's certificate is checked against the server's trust store, the same one as for AAP
  (`portal_ldap_validate_certs`).
- **The base DNs (split in 1.145.0):**
  - `portal_ldap_user_base`: single DN string or list of base DNs searched for **card lookups**; empty falls back to
    `portal_ldap_base`, else the domain root (`DC=corp,DC=example,DC=mil` / DC `defaultNamingContext`).
  - `portal_ldap_group_base`: single DN string or list of base DNs searched for **group lookups and member reads** (including
    `SA-PORTAL-28` preflight); empty falls back to `portal_ldap_base`, else the domain root.
  - `portal_ldap_base` (legacy): single DN string or list of base DNs used as the fallback for **both** when the split
    settings are empty.

#### Users in several OUs (1.145.0)

When a domain has child domains, application partitions, or subordinate references under the domain root, a strict LDAPS (636)
card lookup from `DC=corp,DC=example,DC=mil` is refused (`the search returned a reference it does not follow - not complete`).
The portal log (`portal-log.jsonl`) and the **AD card match** box on **My access** (`/portal/access`) name the rule, both
configured bases (user base and group base), and each unfollowed referral (host and DN, never credentials).

Setting legacy `portal_ldap_base` to a user OU stops referrals for card lookups, **but** also narrows group lookups to that
user OU so `SA-PORTAL-28` fails when groups live in another OU. When standard user accounts and admin/SA accounts live in
different OU trees while groups live elsewhere in the domain, pick **either** option:

1. **List the user OUs in `portal_ldap_user_base` and leave `portal_ldap_group_base` empty** (recommended when you know the user OUs):

   ```yaml
   portal_ldap_user_base:
     - 'OU=Standard,OU=Accounts,DC=corp,DC=example,DC=mil'
     - 'OU=Admins,OU=Privileged,DC=corp,DC=example,DC=mil'
   portal_ldap_group_base: ''
   ```

   Always single-quote DNs in YAML. A single DN string (for example `'OU=Users,OU=SITEA,DC=corp,DC=example,DC=mil'`) still
   works. Card lookups search each listed `portal_ldap_user_base` strictly (referral-free subtree each) and merge the results;
   a card matching accounts in two bases is still refused (never guessed). Leaving `portal_ldap_group_base` (and legacy
   `portal_ldap_base`) empty keeps group lookups (`SA-PORTAL-28` and runtime sync) and member reads on the domain root so
   groups in other OUs are still found. Set `portal_ldap_group_base` only if you also want to scope group lookups to specific
   OUs (or give each group's full DN in `portal_*_groups`).

2. **Use the Global Catalog (`portal_ldap_global_catalog: true`)** (recommended when users are spread across many OUs):

   ```yaml
   portal_ldap_global_catalog: true
   portal_ldap_user_base: ''
   portal_ldap_group_base: ''
   ```

   The Global Catalog answers LDAPS on port `3269` (or StartTLS on `3268` when `portal_ldap_starttls: true`; never plain) and
   searches the whole domain root without returning subordinate referrals. Keep `portal_ldap_user_base`,
   `portal_ldap_group_base`, and `portal_ldap_base` empty so the whole domain is covered in one search, or pair it with a base
   DN list to narrow the search.

### On the job page (1.92.0)

A workflow that waits for an approval shows the decision on its own job page, under the banner: **The check's plan**.

- The time left, *What it will change*, **Open the full report**.
- For an approver who may decide: **Approve** and **Deny**, the same rules, the same question (*Sure?*) and the same log as on `/portal/approvals`.
- For anyone else: why not (the three lines above) and a link to **Approvals**.
- The page asks AAP again every 10 seconds while it waits (3 seconds while it runs). An open panel stays open, and a question being answered is not redrawn.
- **The steps in run order.** They follow the workflow's links (check, gate, approval, apply), not AAP's node ids.
- **Plan ready.** A check that failed on purpose with a plan - the gate after it succeeded, or it left `site_approval_summary` - is *Plan ready*, not a red *Failed*. A check that really failed stays red.

### What it will change

Each of our checks that waits for an approval leaves a short summary of its plan: the job artifact `site_approval_summary`
(`roles/site_approval_summary`, one shared helper).

- **Closed:** one line of counts - *2 changes · 1 host · 1 critical*.
- **Open** (click it): each host and up to 10 of its items, each with its level (Critical, Warning, Low, Info), then *and N more*.
- The checks that write it: the fapolicyd check, the STIG full and drift scans, the checklist import's check, Disk - plan a clean up,
  Service - look, and fapolicyd - allow this: check. Two side by side (Linux and Windows) are one summary.
- A check without one shows only the report button.
- While a check is still queued or running beside another (Linux and Windows), the summary is read again every 10 seconds
  until both are over (1.110.0). It never stays with one half.
- At most 50 items are kept. Only short words of the check's own: no command output, no secret.

### The VM deploy plan

Open the waiting workflow on **Jobs** to see what approval will build. The card shows the change, its CTASKs,
the read time and the ticket digest. Each VM has a table of values and where the job found them.

**From the ticket** means the change or task supplied the value. **Default** means a configured rule or the template supplied it.
**Chosen by the job** identifies a placement the job selected. A warning explains the capacity concern beside the affected value.
An approver can approve the plan with that warning or deny it.

Choose **Change placement...** to select a VM, its cluster, a datastore mounted by that cluster and a folder in its datacenter.
The propose job lists the candidates and explains why a greyed-out choice cannot fit.
A placement can be saved by a person who may decide this approval (`portal_approvers`, `portal_approve_groups`, or the
workflow's own approval groups on the Admin page). Only when the placement job **VM - deploy placement change** is
restricted on its own - a `who` list on its action, or run groups / **Ask once more** saved for its template on the Admin
page - must that person also be allowed to run it.
The portal account needs Approve on the workflow. Someone else must decide your run unless `portal_allow_self_approval` is enabled.

Review the work note and choose **Save the new placement**. The portal launches **VM - deploy placement change** with its AAP account.
The job rechecks the ticket and the fit before writing the `[AAP] Placement changed` note on the change and its CTASKs.
If the job refuses the placement, the card shows its reason. After success, review the rows marked **Changed during approval**
and choose **Approve with the new placement** to continue the workflow.

On **Approvals**, expand **What will be built** to read the values before deciding. The propose job also shows a read-only copy.
If the plan stops before approval, the job page shows the reason, the affected fields and any comment sent to the requester.

### Fewer AAP calls (1.92.0)

The pending approvals are read **once for everyone**, every 10 seconds at most: the page, the job page and every
person's header badge use that one read. A workflow seen for the first time costs three more calls for all the new ones
together (their workflow jobs, their nodes, their check jobs' report and summary), kept while it waits. 30 waiting
approvals: 4 calls the first time, then 1 every 10 seconds, whoever is looking.

## Who started what

Every launch, every refusal and every decision is one JSON line:

- **in the journal:** `journalctl -u site-portal-app` (or `podman logs site-portal-app`). Forward it to your SIEM with
  the rest of the server's journal.
- **in the data volume:** `portal-log.jsonl` in the volume `site-portal-data`.

```bash
sudo tail -5 "$(sudo podman volume inspect site-portal-data --format '{{.Mountpoint}}')/portal-log.jsonl"
```

A launch line holds the person (`user`), the action, the values, the job's id (`job_id`), the limit and the time
(`at`, UTC). A decision line holds the approver, `approve` or `deny`, the approval's id and who had started it.

**Who may see a job.** A job's page at `/portal/jobs/<id>` shows its values, its output and its results. Only three
kinds of people see it: the person who started it, the approvers (`portal_approvers`), and the people its action
allows (its `who`, else `portal_runners`). The same rule holds for each step of a workflow and for the approvals
list. Anyone else gets *Not here*, the same answer as for a job that does not exist, so the page never says that a
job number is in use.

## Pick a host, then a finding

An action that takes a report job and a finding (`report_job`, `finding_id`) no longer asks anyone for ids. Opened from
the Actions page, it has three steps. A report's button still goes straight to the confirm page, as before.

1. **Host.** One host, or up to five (one per line, or separated by commas). The field suggests the hosts of
   `portal_inventory` as you type.
2. **Finding.** The portal lists what the reports found on each host, as ticks: *"/var is 96% full - Health check - Linux
   - today 06:00 (job 4711)"*. The newest is ticked; tick any others. **Skip this host** leaves a host out.
3. **Confirm.** One finding: the usual confirm page, with the job and the finding under *Details*. Several: one page that
   lists every host and finding, and **Run** starts each as its own job, with its own approval where the action has one.

- **What is read.** The job templates that run a report playbook (`finding_ref_report_playbooks` and `_extra`, matched
  against the playbook's path in the project, without regard to case) are found once, all pages of AAP's answer. For each, its last `portal_finding_jobs` (5) runs that
  finished within `portal_finding_days` (7; at most `finding_ref_max_age_days`, 14). A job counts by its own playbook,
  not its template's. Successful and failed
  runs are both read, because a report that found something ends *failed*. Only findings of the action's `kinds` (and
  `when`) on the picked host are listed.
- **Each finding once.** Only the newest occurrence of a finding is listed. The same finding in an older run, or in another
  report, is folded under *Older runs (n)*.
- **Nothing found.** The page names the reports and times it read, and links to the report website.
- **The checks stay.** Run checks every value again, and the fix job reads the finding back from the report job
  (`finding_ref`), as for a report's button. The rate limit and *Running already* apply to each job on its own.
- **The cap.** One confirm page starts at most `portal_pick_max_launches` (10) jobs; over that, the page says so.

**The account.** The portal's AAP account needs **Auditor** on the organization of the report job templates, to read their
jobs and artifacts (a read only role). The deploy checks it and names the report playbooks it can see no job of.

The job *AAP - set up portal actions* gives the role when `portal_setup_portal_auditor: true` (default false: you give it in
AAP yourself). It never gives a write role.

| Setting | Default | What it does |
|---|---|---|
| `portal_finding_days` | 7 | how far back the report jobs are read (14 at most) |
| `portal_finding_jobs` | 5 | the last this many runs of each report playbook |
| `portal_finding_playbooks` | the report playbooks of `finding_ref` | which playbooks count as reports |
| `portal_theme_season` | `report_theme_season` (`none`) | 1.115.0: the Christmas theme on the portal - `none`, `christmas` or `auto` (Dec 1 to Jan 6); see *The Christmas theme* above |
| `portal_motion` | `auto` | What moves: the running icons and the stripe, and (1.87.0) the pages' motion - see *What moves* below. `auto`: it moves unless the system asks for reduced motion. `always` overrides the system's reduced-motion request (use only if the site agrees; a Windows image may turn animations off by policy). `off`: never. Print is still in every mode |
| `portal_pick_max_launches` | 10 | jobs one confirm page may start (1 to 200) |
| `portal_pick_max_hosts` | 50 | the hosts the finding steps take at once, groups counted by their hosts (1 to 500) |
| `portal_setup_portal_auditor` | false | the setup job gives the account Auditor on `portal_setup_organization` |

## Adding your own action

Your own actions go beside the built-in ones, in `all.yml` (or your group_vars). Nothing in the repository is edited.

| Setting | What it does |
|---|---|
| `portal_actions_extra` | your actions: a mapping, the shape of `actions.yml`'s `actions`, checked by the same rules |
| `portal_actions_off` | the built-in actions to hide: a list of their names |
| `portal_setup_templates_extra` | job templates for the setup job to make: a list, the shape of `workflows.yml`'s `templates` |
| `portal_setup_workflows_extra` | workflows for the setup job to make: a list, the shape of `workflows.yml`'s `workflows` |

A name a built-in action, template or workflow already has is an error that names the setting, and nothing is changed. To
replace a built-in action, list it in `portal_actions_off` first. A name in `portal_actions_off` that is no action is an
error too.

**Example: the Linux health check on one host.** The action, the job template it runs, and the run order:

```yaml
portal_actions_extra:
  health_one_host:
    title: Health check of one host
    summary: Runs the Linux health check on one host.
    area: Health
    aap: {type: job, name: "Health check - Linux (portal)"}
    vars:
      target: {kind: inventory_host, label: Host}
    limit_from: target
    approval: false
    fixes: false                  # it only reads
portal_setup_templates_extra:
  - name: "Health check - Linux (portal)"
    playbook: playbooks/health_check.yml
    credentials: [machine]        # a kind of portal_setup_credentials
    prompts: {variables: true, limit: true}
    description: The Linux health check on one host, for the portal
```

1. Put both blocks in `all.yml`. A new `area` (here *Health*) is a new group on the Actions page.
2. Run **AAP - set up portal actions**: it makes the template and gives the portal's account **Execute** on it.
3. Run **Site portal - deploy**. The card *Health check of one host* is on the Actions page.

Without the setup job, make the template in AAP yourself (Prompt on launch for **Variables** and **Limit**, and give the
account **Execute**); the deploy then says *Off* with the reason until it is there.

## The Actions page, Run and Details

The Actions page (`/portal/`) is the portal's front door. It shows every job from AAP that the account may run and that carries the
label, and the portal's own actions.

**Grow a Linux volume** under Linux checks one host and shows the volumes that can grow.
**Grow volume** on a disk finding preselects its mount. Choose **Max available** or **Less**
in whole GiB and review the commands. [Workflow 54](LVM_GROW.md) waits up to eight hours
for approval and stops if the available room changes.

1. **The strip** says *Connected - AAP: 25 jobs found* (or why AAP could not be asked) and when it was last read. **Refresh** reads AAP again now.
2. **The four tiles** are filters: All, Job templates, Workflows, and *Last run failed*. They are links, so they work without scripts.
3. **The search** looks in the name, the description and the labels. Press **/** to jump to it; *13 of 13* says how many cards show.
4. **The cards are grouped by area**, with a heading and a count for each: *Linux*, *Windows*, *Active Directory*, *VMware*, *Horizon*, *NetApp*,
   *Network*, *STIG*, *Certificates*, *Tickets & incidents*, *ACT*, *Admin*, then any other area (a `portal-area:X` label or your rule), then *Other*. The tiles and the search filter inside the groups, and a group with nothing to show hides.
5. **A card** has its type (*Job template* or *Workflow*), *Approval* on a workflow that waits for a person, the last run with its status,
   the template's labels (not the portal's own), **Details** and **Run**. A template with no description says *No description*.
   While a card's last run is still going, the page asks for it again every 15 seconds and shows its end (1.79.6). The portal reads the last
   runs from AAP at most once a minute, so the end shows within about a minute. The *Details* panel is a snapshot of when you opened it.

**Why isn't my template here?** Under the strip, a closed panel says what the last read of AAP found, so nobody has to read the deploy log.
It names how many templates the account may run, how many of them carry the label, and each template it skipped with the reason.
A line in amber names the labelled templates the account may **not** run: give the portal's account **Execute** on them.
The panel shows names and reasons only. It is as of the last read: **Refresh** reads again.

**Run** opens a dialog: the survey's questions (required ones with a star), the host picker where the template has a Limit, a note
(*Runs in AAP under the portal's account. The portal records you as the person who asked for it.*), **Cancel** and **Launch job**.
Without scripts, Run is a link to the confirm page. An action that asks for a host and then a finding keeps its own steps.

**Details** is a panel (a page without scripts) with the description, the type, the labels, what it asks for, the survey's questions
(names and types only - never a default), its last five runs and Run.

## Card icons

On the Actions page, the portal first checks the AAP template for a `portal-icon:<name>` label. For example,
`portal-icon:users` selects the group-of-people icon. Set `portal_label_icon` to use a different prefix.
The portal hides labels with this prefix and skips unknown icon names.

Without a valid override, the first matching rule on the AAP template name chooses the icon, even when the card has a custom title.
For example, *Cancel a scheduled restart* gets `cancel`, and *Certificate report* gets `cert`. If no rule matches,
the card uses its group's icon. *Other* and custom groups use `job`. The group also sets the tile tint. Off cards use grey.

| Selectable icons | Names |
|---|---|
| Name rules, in priority order | `cancel`, `restart`, `restore`, `cleanup`, `deploy`, `patch`, `expand`, `connect`, `health`, `troubleshoot`, `stig`, `cert`, `snapshot`, `backup`, `sync`, `setup`, `ticket`, `ask`, `report` |
| Additional group and fallback icons | `linux`, `windows`, `users`, `server`, `desktop`, `storage`, `network`, `admin`, `job` |

The pen beside **Changes servers** follows the template name independently of the icon. It appears for
`restart`, `reboot`, `shut down`, `cancel`, `expand`, `space request`, `deploy`, `install`, `patch`, `apply`, `approved`,
`allow`, `delete`, `clean up`, `cleanup`, `change`, `load`, `push` or `restore`. A name containing `(dry run)`,
`- check`, or the word `plan`, `report` or `finder`, or the words `nothing is sent`, suppresses the chip.

## Quick ways around

These need scripts and are kept in this browser only; without scripts every page works as before.

- **Pin an action.** The star on a card puts it in a *Pinned* group on top; the star again puts it back. A pin is per browser.
- **Fold a group.** A click on an area's heading folds its cards (and again opens them). A search or a filter shows what matches, folded or not.
- **A toast when your job ends.** On any portal page, a small message says *Succeeded - <action>* (it goes away by itself) or *Failed - <action>* (it stays until you close it), with a link to the job.
- **Run again with the same answers.** On a finished job, the button opens the confirm page of its action with the answers filled in (never a password); you press Run there.
- **Keyboard.** `/` searches the actions, `g a`, `g j` and `g p` go to Actions, Jobs and Approvals, `?` lists them. They are left alone while you type in a field.

## Which area a found template is in

Each found template gets an area, the first of these that says: **1.** its `portal-area:<area>` label; **2.** its area in the job catalog
(`aap/job_templates.yml`, or your own catalog when `aap_templates_catalog` names one; an `area` on each entry: a job template by its
playbook, a workflow by its name; the deploy reads the file when it is there); **3.** your own rules, `portal_area_rules`; **4.** the name rules below; **5.** *Other*, last.
**Details** says which one: *Area: VMware (from its name)*. The sections are the twelve below in that order, then any other area A to Z, then Other.

The name rules (the same rules give every catalog entry its area): the first that matches wins, `*` is any text, any case.

| Area | Names |
|---|---|
| Admin | `AAP - *`, `Site portal - deploy`, `Report website*`, `Workflow gate*` |
| Tickets & incidents | `ServiceNow*`, `Site portal - open ticket`, `Outage*`, `SOP*` |
| ACT | `ACT - *`, `ACT for *`, `Apply approved ACT fix`, `Fix with approval (ACT)` |
| STIG | `STIG*`, `Windows STIG*`, `Evaluate-STIG*`, `POA&M*`, `Checklists imported*`, `Weekly compliance`, `Windows weekly compliance`, `Security posture`, `Tenable.sc*` |
| Certificates | `*certificate*`, `PKI*`, `*trust store*` (every platform) |
| Active Directory | `Active Directory*` |
| Windows | `Windows*` |
| NetApp | `NetApp*` |
| Horizon | `Horizon*` |
| VMware | `VM *`, `VM - *`, `VMware*`, `ESXi*`, `vCenter*` |
| Network | `Network*`, `SolarWinds*`, `Cisco*` |
| Linux | `Linux - *`, `fapolicyd*` (in the catalog: every name no rule above names) |

A template of yours that no rule names is in *Other*: give it a `portal-area:` label or a `portal_area_rules` entry.
A template with several `portal-area:` labels (an old one left beside the new one) is in the one that is its area in the job
catalog; when none is, in the first by name.

```yaml
portal_area_rules:
  - {match: "Site - patch *", area: Patching}
```

## Ticket insights

**Operations → [Ticket insights](PORTAL_INSIGHTS.md)** shows Overview and the Action queue at
`/portal/insights`. It uses the same read-only report database credential as the Active Directory page.

## The Active Directory page

The portal's **Active Directory** page (`/portal/ad`) shows the AD health job's runs from the report database
([REPORT_DATABASE.md](REPORT_DATABASE.md), *The AD runs for the portal*). The portal draws it from the database. It has
no static page behind it.

- **The live line**: the AD checks as of the newest run, the AD job's next scheduled run, when SolarWinds was read, a
  link to that run's full report on the report website.
- **At a glance**: the status now, DCs read, DCs with a problem (since when), SolarWinds down or warning, replication
  failing (since when), replication late, the AD job's runs in 24 h, the worst DC of 7 days.
- **Replication matrix** uses the domain report’s convention. The source DC is the row and the receiving DC is the
  column, grouped by AD site. Each cell shows the worst partition’s age at the time of the job. Low starts at 4 h,
  Warning at 6 h and Critical at 24 h by default. Consecutive failures give at least Warning. A dash means the
  partition has never replicated, **?** means replication was not read, and **·** marks DCs that are not partners.
  Select a link with a click or Enter to see each partition’s last success, consecutive failures and recorded error,
  with a copyable `repadmin /showrepl <DEST> /verbose` command. The matrix and partition details work without JavaScript.
- **Links, worst first** lists every recorded directional pair. Above `ad_repl_matrix_max_dcs` (default and maximum
  12), the grid shows source site × destination site. Opening a site cell shows its worst pair.
- **Replication map** uses the domain report’s map renderer. Lines show the worst replication between two sites.
  As in the report map, a failing connection is red. Sites use the portal deploy’s `portal_site_map_coords` coordinates and `ad_site_map` aliases. With no positions or a single
  shared location, sites form a ring. Select a site to inspect replication between its DCs.
- **Domain controllers** lists each DC worst first with its current status, time in that state, 24-hour run strip,
  SolarWinds status and worst problem. Open a DC for its saved identity, read coverage and problem texts from that run.
- **DCs with a problem, last 7 days**: a chart (the worst run of each 2 hours) and the last runs as a table.

Each block shows the age of its source run as **AD job, N min ago**. After `portal_ad_old_minutes` (90 by default),
current AD states turn grey and show **?**. Partition timestamps and DC history remain available as records of the job.
The matrix, map and DC details use the existing `ad_run`, `ad_dc` and `ad_link` tables with the read-only report login.
They need no LDAP connection or additional AD rights.

While someone has the page open, the server reads the database every minute and SolarWinds every `portal_ad_seconds`
(600). One read serves every viewer. The page asks the server every minute, with an ETag. A DC whose state changes
between two reads gets a toast.

Each state is said, never shown as current:

| What | The page |
|---|---|
| No database login on the deploy | "The report database is off here", and how to turn it on |
| The database could not be read | the last answer, "not read just now (why)", with its time |
| No AD run kept yet | "No AD run in the report database yet" |
| The newest run is older than `portal_ad_old_minutes` (90) | "N h old: the AD job has not run since" |
| No SolarWinds login | the SolarWinds column says "not read" |
| SolarWinds' last read is older than its interval (nobody looked for a while) | the last known, "not read now", read again at once |
| The portal does not answer, or not within 20 s | "Not live", the last answer said as not now, its ages growing |
| Replication was not read (no rights, not reached) | "Replication was not read", never "all links fine"; only some DCs: said |
| The AD job found no DC (its read of the domain failed) | "DCs read: none", the run critical in the history |
| A DC not in SolarWinds, not matched, or another domain's node | not "up": the SolarWinds column says which |

**Set it up.** No hand steps:

1. The template setup job (*AAP - set up job templates*) attaches the **Report database** credential to *Active
   Directory health report* (`report_db`) and to *Site portal - deploy* (`report_db_reader`: the read-only account
   `report_reader`; without it, `report_db`). Map both in `aap_templates_credentials`.
2. Run *Site portal - deploy*. It puts the login in a podman secret (`site-portal-reportdb`) and checks it from the
   controller: a login that can write is a warning (the portal only reads), a database that cannot be reached is said.
   The deploy never fails on it.
3. The AD job's next run makes its tables (`ad_run`, `ad_dc`, `ad_link`) and keeps the run.

Two AD templates (two forests): `portal_ad_template` is the one the page shows; empty shows the newest run's.
`portal_ad: false` turns the page and its menu entry off.

## The NetApp page

The portal's **NetApp** page (`/portal/netapp`) shows *NetApp - refresh volume list*'s newest run from the report
database: At a glance, the Space runway (each LUN and volume, VMware datastores first, each least free first, its VMware datastore, a search box,
and **Expand…**), the aggregates, SnapMirror, health and performance. [NETAPP.md](NETAPP.md), *The live page*, has
what each part shows and its settings; [REPORT_DATABASE.md](REPORT_DATABASE.md), *The NetApp page's runs*, the tables.

- **Expand…** opens this portal's own Run dialog for *NetApp - expand a volume* (a found template: its survey form)
  with the LUN or volume picked - the survey's current choice, key included - and **Job type Check**. The Run dialog
  shows a Job type (Check or Run) for every job template that has *Prompt on launch* for its Job type - **Check** is picked
  at first (1.129.0), Run only on purpose; it is sent to AAP with the launch and kept in the portal's log. Other templates are not changed.
- The button is off, with the reason, when the portal does not offer the template or the person may not run it:
  "needs Execute on NetApp - expand a volume".
- The server reads the database at most once a minute while someone has the page open; the page asks every minute
  with an ETag. The **NetApp** tab shows only once the database has a run (asked every 5 minutes).
- Under the strict CSP: the page is drawn by `static/netapp-page.js` (no inline script or style).

**Set it up:** the read-only **Report database** login on *Site portal - deploy* (as for the Active Directory page) and
the writer's on *NetApp - refresh volume list*. `portal_netapp: false` turns the page and its tab off.

## The ops-center wall (1.130.0)

> **Retired.** Since 1.189.1 there is no wall page: `/portal/wall` only opens **VI & NetApp**, with the **TV view** button for a
> big screen. The layouts and links below are history; the wall's data feed and its settings still supply VI & NetApp.

The **wall** (`/portal/wall`; its tab is named by `portal_wall_title`, by default your `outage_ops_center`, else
"Ops center") is one page for a wall screen or a desk: only the *wall conditions* light it, routine alarms never do.
Stage 1 has **VMware** (live) and **Storage** (NetApp); VDI, Active Directory, Outages & problems and Network show as
grey tiles "Not on the wall yet".

- **Wall layout:** `portal_wall_style` selects `lights` (legacy area overview), `cockpit` (gauges and the Now strip),
  or `map` (sites and the last 4 hours). These layouts follow the portal’s **Look** and Auto/Light/Dark setting.
  Links can set `?style=lights|cockpit|map`, `?area=overview|storage|vmware|watch`, or `?kiosk=1` for full screen.
- **Every gauge, tile, counter, light and row opens a detail card:** what is wrong, since when and for how long, the
  value against its threshold, what it touches (the VMs and datastores on a host that is down, the hosts of a
  cluster, the datastores on an aggregate), the source and its age, and where to check it (the vSphere Client or ONTAP
  System Manager path). A datastore opens its **storage path**: the datastore as vCenter sees it, then its LUN /
  volume and aggregate from the NetApp read, each with a bar and the thresholds. **Full page** goes to the NetApp page
  (not in kiosk).
- **Critical is loud** (red, an icon and the word, first in the Now strip and in a banner); OK stays quiet.
- **Freshness, one rule:** every source shows *as of* and its age; **LATE** (amber) after 3 minutes, **STALE** after
  10 minutes. Stale data is never green: a hollow grey **?** and "Not current", the last values grey. A vCenter whose
  login failed or that does not answer is a critical condition of its own. No "days until full" anywhere on the wall.
- **What the wall watches** (in the area menu) lists every wall condition with the thresholds in force, where each is
  read from, and what is left off the wall.
- **One portal, one enclave:** `portal_wall_enclave` (default: `site_enclave`) is shown beside the title. There is no
  enclave switch on the page; each enclave's portal has its own wall.

### Legacy wall styles

The deploy normalizes configured `strata`, `metro`, and `relay` styles to Cockpit. Legacy links and saved styles use the deployed layout. Use the ANCC tabs to change views.

### Share to Teams (1.135.0; unified 1.145.0)

Every shareable surface across the portal, Operations pages, ANCC wall, and web reports uses one **`Share to Teams`** control that writes the picture card (`image/png`) and formatted message (`text/html` + `text/plain`) together on the clipboard (command/code blocks keep a plain **`Copy`** of the raw command only):

- **`Share to Teams`** shows four states (*Copying…*, *Copied* only after the clipboard write resolves, *Text only* with why, *Copy failed* with why) and automatically offers **Save picture** + **Select text** on failure or over plain HTTP / browsers without `ClipboardItem`.

In Teams: click the chat box, then Ctrl+V. The clipboard needs the portal's HTTPS address (it has one).

Shared from a condition that has cleared, the text and picture say *CLEARED* and when it was open; shared from one that is
no longer in the latest read, they say when it was last seen.

Since 1.140.0, every portal server list (Network & AD health wall, Active Directory domain controller status table, and VMware cluster ESXi hosts) also includes per-row checkboxes (**Space** to toggle, **Shift+click** for a range), a live **`n selected`** count, **Clear**, visible keyboard/click cues, a per-row **`Share to Teams`** control, and a toolbar **`Share to Teams`** control with count pill (sharing ticked rows when selected, or all shown rows when nothing is ticked) as rich HTML + plain text and a ~700 px PNG Teams picture card.

Since 1.141.0, the ops wall adds two report-card Teams shares using the same dark card style and unified **`Share to Teams`** control:

- **ESXi host unexpected outage card** (on the VMware area and `?open=card:esxi`): lists down ESXi hosts from the live vCenter collector, automatically excluding maintenance mode, quarantine, standby, recent vCenter reboot/shutdown/maintenance tasks (within `portal_wall_planned_reboot_minutes`), and host globs in `portal_wall_planned_reboot`. Each down host nests its affected VMs (**VM | Service | Powered state | HA restarted elsewhere?**), ordered worst first with total and per-host counts, and `Wall: <url>` last. Missing or stale vCenter fields stay grey **not read**, never green.
- **Capacity card** (on the Storage area and `?open=card:capacity`): lists full VMware datastores (`DS`, using `portal_wall_datastore_warn` / `_crit`) and NetApp ONTAP volumes (`VOL`, using `portal_wall_volume_warn` / `_crit`) from live vCenter and ONTAP reads — **Name | Where | Used %** (with configured warning/critical limit ticks drawn on each bar) **| Free | Days to full** (computed from persisted live capacity trend samples over `portal_wall_capacity_trend_days`, or *no trend*). Ordered fullest first with header `<site> · <time> · n over critical, n over warning`, link last, readable with 40 rows at 2× HiDPI PNG, and grey **not read** whenever a source or field is missing or stale.

### SolarWinds wall feed

Attach **SolarWinds (read-only)** to **Site portal - deploy** to populate the Ops board. Since 1.150.0,
legacy Services, Cockpit, and Ops monitor links redirect to the Ops board. This includes `?view=services`,
`?view=cockpit`, `?view=monitor`, `?area=monitor`, and `?area=fleet`. The portal also maps saved defaults
for the retired views to the Ops board.

**Where it comes from:** SolarWinds, read by the portal itself with the portal's "SolarWinds (read-only)" login,
SWQL SELECTs only (`Orion.Nodes`: NodeID, Caption, DNS, IPAddress, Status, StatusDescription, Vendor, MachineType,
ResponseTime, PercentLoss, UnManaged, LastSync; `Orion.Container` and `Orion.ContainerMembers` for the groups, every
15 min), every `portal_wall_monitor_seconds` while the wall is open, in a thread of its own (a refused
SolarWinds login never stops a vCenter login, and waits `portal_wall_auth_retry_minutes` before the next try). vCenter: the
wall collector reads each VM's `guest.ipAddress` and `guest.hostName` while the SolarWinds feed is enabled.

| Setting | Default | What it does |
|---|---|---|
| `portal_wall_monitor` | `true` | On by default. Set `false` to disable the SolarWinds wall feed and Ops board. |
| `portal_wall_monitor_seconds` | `60` | how often SolarWinds is read (60 to 3600); LATE / STALE stretch with it |
| `portal_wall_monitor_group_by` | `groups` | SolarWinds' groups (a node in each group it is a direct member of), or `custom:<property>` - a node custom property such as `custom:ServiceGroup` |
| `portal_wall_monitor_groups` | `[]` | only these groups, in this order (any case); the rest under *Workloads (no group)* |
| `portal_wall_monitor_vm_match` | `["*VMware*"]` | Vendor / MachineType globs that make a node a VM (for *not found in vCenter*) |
| `portal_wall_monitor_vm_exclude` | `["*ESX*", "*ESXi*", "*vCenter*", "*VCSA*", "*vSphere*", "*Photon*", "*vCenter Server*"]` | Vendor, MachineType, OS, or node name globs (any case) excluded from VM matching and Services (ignores ESXi hosts and vCenter appliances) |
| `portal_wall_monitor_max_nodes` | `10000` | at most this many nodes read (100 to 50000) |
| `portal_wall_monitor_poll_stale_minutes` | `15` | a node SolarWinds itself last polled (`LastSync`) longer ago is not current: grey, never green, never a recovery |

The deploy summary's *Wall:* line ends with *Ops monitor on (by groups)* with default grouping, and omits it when `portal_wall_monitor: false`.
The monitor's CA goes to its reader only. The shared trust bundle stays the same.

### Network & AD health and Site map (1.138.0)

1.138.0 adds two live operational views built for all ten portal looks, light and dark, at 800 px, 1280 px, and 1920 px board mode, using only the portal's existing read-only feeds (SolarWinds SWIS `SELECT` queries and the report database's AD health runs — never static data):

- **Network and Active Directory health** were separate wall views (retired; the addresses open VI & NetApp). Both used `/portal/api/wall/health` when enabled. See the networking switch below.
  - Shows **only important wall conditions** grouped into three buckets: **Down / unreachable** (nodes confirmed down across `portal_wall_down_polls`, down WAN uplinks, DCs failing two consecutive AD checks, or critical AD service/FSMO faults), **Full / near capacity** (`Orion.Volumes` above `portal_wall_volume_warn` / `_crit` and sustained WAN utilization above `portal_wall_wan_util_warn` / `_crit`), and **Sustained errors** (AD replication failures/lag above `portal_wall_ad_repl_warn_hours` / `_crit_hours`, sustained interface errors above `portal_wall_if_err_warn` / `_crit`, and sustained WAN RTT/loss breaches holding for `portal_wall_sustained_minutes`). Short blips, unmanaged nodes, and leaf devices behind a down parent stay off the wall and are listed in the **Suppressed** drawer.
  - Includes live feed freshness pills, 4 KPI tiles with rolling 4 h sparklines, Spotlight strip, 4 h limit-banded trends, DC-to-DC AD replication matrix, monitored estate node squares, 4 h timeline, a slide-over detail drawer with **Copy Teams summary**, and a **1920 Board** mode (`?area=health&board=1`).
  - Missing, unconfigured, failed, or stale feeds always show grey **Not read** / **Not current** with the exact reason — never green.
- **Site map** (`/portal/sitemap`, alias `/portal/wall/map`, API `/portal/api/sitemap`, enabled by `portal_site_map: true`):
  - Plots the coordinates and WAN links configured for the site. SolarWinds supplies the live status.
  - Works completely **offline** (zero internet requests): coastlines are drawn from the locally bundled Natural Earth 1:110m vector land polygons (`static/wall-land.js`).
  - Supports pan/zoom, spatial clustering with multi-segment status rings and cluster popovers, curved inter-site WAN links, distinct accessible status pin shapes (critical octagon, warning diamond, stale dashed hollow circle, OK circle), region quick-zoom pills derived from placed sites, **Auto-tour**, **1920 Board** mode (`?board=1`), and a site/WAN detail drawer with RTT limit trend and Teams summary copy.

| Setting | Default | What it does |
|---|---|---|
| `portal_wall_health` | `true` | Enable Active Directory health and allow Network health when networking views are enabled |
| `portal_wall_health_seconds` | `60` | SolarWinds SWIS poll interval for Network & AD health and Site map (30 to 3600 s) |
| `portal_wall_ad_repl_warn_hours`, `portal_wall_ad_repl_crit_hours` | `6`, `24` | AD replication lag warning and critical thresholds in hours |
| `portal_wall_volume_warn`, `portal_wall_volume_crit` | `85`, `95` | `Orion.Volumes` percent-used warning and critical limits |
| `portal_wall_if_err_warn`, `portal_wall_if_err_crit` | `1.0`, `2.5` | Sustained interface error/discard rate warning and critical percentages |
| `portal_wall_wan_util_warn`, `portal_wall_wan_util_crit` | `75`, `90` | Sustained WAN uplink utilization warning and critical percentages |
| `portal_wall_wan_rtt_warn`, `portal_wall_wan_rtt_crit` | `80`, `150` | Sustained WAN round-trip latency warning and critical limits (ms) |
| `portal_wall_wan_loss_warn`, `portal_wall_wan_loss_crit` | `1.0`, `3.0` | Sustained WAN packet loss warning and critical percentages |
| `portal_wall_sustained_minutes` | `15` | Minutes a metric breach must hold before appearing on the wall (1 to 240) |
| `portal_wall_down_polls` | `2` | Consecutive down polls required to confirm a node/WAN outage (1 to 10) |
| `portal_site_map` | `true` | Enable the offline Site map page (`/portal/sitemap`, alias `/portal/wall/map`) |
| `portal_site_map_coords` | `{}` | Latitude and longitude by site code for `/portal/sitemap` |
| `portal_site_map_links` | `[]` | WAN links to draw between configured sites |
| `portal_wall_network_match` | `["*Cisco*", "*Juniper*", "*Palo Alto*", "*F5*", "*Riverbed*"]` | Case-insensitive MachineType or Vendor globs for network device status on WAN links |
| `portal_wall_network_views` | `false` | Enable the Network view |
| `portal_my_access` | `true` | Enable the read-only My access page (`/portal/access`, alias `/portal/my-access`) |
| `portal_zero_trust` | `false` | Enable the Zero Trust tracker tab (`/portal/zta`, alias `/portal/zero-trust`; see [docs/PORTAL_ZERO_TRUST.md](PORTAL_ZERO_TRUST.md)) |

#### Site map: coordinates by site code and WAN links

Set the map coordinates and WAN pairs in `playbooks/group_vars/all.yml` or on the **Site portal - deploy** template, then rerun the deploy.

```yaml
portal_site_map_coords:
  xb02: [39.4, -93.2]
  xa01: {lat: 50.1, lon: 8.7}
portal_site_map_links:
  - [xb02, xa01]
```

The site code is characters 3–6 of the short hostname, with two letters followed by two digits. For example, `NPXB02.corp.example.mil` matches `xb02`. Matching is case-insensitive.

Each valid coordinate entry gets a pin. Use `[lat, lon]`, `{lat: ..., lon: ...}`, or `{latitude: ..., longitude: ...}`. Latitude must be between −90 and 90 and longitude between −180 and 180. The map skips malformed values and `(0, 0)` and shows a warning. The worst matching node status determines the pin colour. A pin with no matching nodes is grey and shows **no nodes with this code**. A key with the wrong format still gets a pin when its coordinates are valid and produces a warning.

The map draws only the WAN pairs listed in `portal_site_map_links`. It warns and skips a pair if either endpoint lacks valid coordinates. At each end it checks the network devices and SolarWinds interfaces on inter-site topology connections. A down device or WAN interface at either end makes the link red. A warning makes it amber. It is green when both ends are up and grey when status is unknown.

With `portal_wall_network_views: false`, **Network** shows **Coming later - networking is being rebuilt** and its view does not fetch data. **Active Directory health** and the **Site map** remain available through their own settings.

### Put VI & NetApp on a TV (1.189.1)

1. **The screen:** a TV (1080p or 4K) and a small PC or thin client on the network; its power plan never sleeps and
   never turns the screen off.
2. **Edge opens the TV view full screen at start-up:**

   ```
   msedge --kiosk "https://<portal>/portal/ops?wall=1" --edge-kiosk-type=fullscreen --no-first-run
   ```

   Add `&site=SITEA` for one center. The old styles, areas and rotation (`?style=`, `?area=`, `?rotate=`) are gone.
3. **Who the screen signs in as:** an operator signs in with their card at the start of a shift; the screen needs the
   **VI & NetApp** right (Admin > Access).

### The preview banner (portal_wall_preview)

While `portal_wall_preview` is `true` (the default), each wall layout, including kiosk mode,
shows a thin amber banner that cannot be closed: *"Preview - a light may show OK when data is missing or late. Check
vCenter / NetApp before acting."* The wall is built never to show green on missing, old or failed data, but until your teams
have used it for a while, treat a green light as a hint, not a proof. Set `portal_wall_preview: false` and run the portal's
deploy again to take the banner away.

### Where the wall's data comes from

| Area | Source | How often | Freshness on the wall |
|---|---|---|---|
| VMware: hosts, clusters, datastores, VMs, CPU and memory | each vCenter, read by the portal itself | every `portal_wall_seconds` (60) | live |
| Storage: aggregates, nodes, SnapMirror, volumes and LUNs offline | each ONTAP cluster of `portal_wall_ontap_clusters`, read by the portal (the "NetApp ONTAP" credential on the deploy) | every `portal_wall_seconds` | live |
| Storage, without live ONTAP | **not on the wall** ("not on the wall yet") - the report database is never a light | - | - |
| The storage path behind a datastore | *NetApp - refresh volume list*'s newest run in the report database: **information only** | as that job runs (15-30 min) | said in words ("from the NetApp refresh, 20 min ago"); neutral bars, never a status |

**Storage on the wall is live ONTAP only.** The lamps, counters, SnapMirror and node checks, the aggregates and the Map's
storage dots come only from the portal's own reads of `portal_wall_ontap_clusters`. The NetApp refresh in the report
database is 15-30 minutes old by design, so it never lights, greys or clears anything on the wall; it only fills the
datastore -> volume / LUN path card, as information.

**The collector, read-only by construction.** It runs inside the portal service and reads whether or not anyone looks
(the "sustained for 15 min" rule needs its own history; the history is in memory, so after a restart a CPU or memory
condition needs the full window again).
- vCenter: **one login, kept** (the session cookie reused; a new login only when vCenter says the session is gone).
  Each cycle reads the inventory through a container view and RetrievePropertiesEx. For red or yellow hosts with triggered
  alarms, one additional property query resolves only the referenced alarms' `info.name`. All property reads follow pagination.
  Case variants and short names that match a listed FQDN on the same port share a source. The log identifies each dropped
  short name. Successful reads with the same vCenter `about.instanceUuid` also merge, with the FQDN preferred.
  Only these calls exist in the code: RetrieveServiceContent, Login, Logout, CreateContainerView, DestroyView,
  RetrievePropertiesEx, ContinueRetrievePropertiesEx, CancelRetrievePropertiesEx - any other is refused before it is
  sent (a test checks it).
- ONTAP: HTTPS **GET only**, each with `fields=` limited to what the wall shows (any other verb is refused before it is
  sent).
- **Stop on any doubt (the lockout guard).** The accounts are the site's existing ones, shared with the AAP jobs and
  rotated by your password vault - a locked account would stop those jobs too, and a stale copy that kept retrying could
  lock one. So the wall never sends a password twice into a doubt:
  - **Anything but a clear success stops every login.** After the password left (a vCenter login, every ONTAP GET),
    anything other than a clear success - a refusal, HTTP 401 / 403 / 407, *NoPermission*, a timeout, a lost or odd
    answer, an HTTP 5xx - stops every wall login to **every** vCenter and **every** ONTAP cluster at once: the cycle ends
    there, nothing more is sent (no Logout either). The wall shows "Logins stopped at HH:MM: <source> <reason>. Fix the
    cause (password, account), then run Site portal - deploy." It stays stopped across restarts.
  - **How to resume:** fix the cause (the password in AAP, the account), then run **Site portal - deploy**. Every deploy
    writes a new reset token into the portal's data volume (`wall-reset-token`) before the service (re)starts; a stop
    records the token that was there when it happened, and only a different one starts the logins again - the wall sees
    it within a minute and tries once. A restart alone never starts them. One deploy can cost at most one refused login.
  - A source that could not even be reached (no connection: nothing was sent) is tried again the next cycle.
  - **Written ahead, one collector, one host.** Before every poll the attempt is written to the journal
    (`wall-backoff.json` in the portal's data volume) - no write, no poll; a poll still marked when the portal starts is a
    stop. When a deploy needs to restart the portal, it stops the service, records any interrupted poll against the
    previous token, then writes the new token and starts the service. One collector per data volume (it holds `wall-collector.lock`; a second one waits for it) and **one portal host
    runs the wall**: the deploy refuses to put the wall's logins on more than one host in a run, and says so on every run
    - never turn them on on a second portal host in a separate run (two walls would each log in on their own).
  - **Any doubt about the journal is a stop** (missing, unreadable, not valid or contradicting itself, over 64 KB, a link or
    a pipe) until the next Site portal - deploy, which writes a clear one (a first deploy too).
  - One thread reads every source in turn; a vCenter login counts only on a whole answer (its session key and cookie); a
    vCenter whose session expired logs in again through the same gate; nothing is sent after the portal stops the
    collector; settings the portal cannot read turn the wall off (said in the log), never the portal.
- An entry of `vmware_vcenters` or `ontap_clusters` that is no host (or no https address) is left out and said once in
  the portal's log; it never stops the portal. `https://vc01.example.mil/sdk`, `vc01:8443` and `[2001:db8::1]` all work.
- A login that is there but gives no source (no vCenter address, the cluster list empty or every entry left out) is said once
  in the portal's log (`"event": "wall", "collector": "no sources"`, a reason per area), and the tile says it - for example
  *vCenter login present but no vCenter address: set portal_wall_vcenters*.
- **No overlap:** one thread, one source at a time; a cycle starts only after the last one ended.
- **The page keeps itself honest:** it redraws the moment any source goes LATE or STALE (it never waits for the next
  answer), and when the portal itself does not answer a read it says **Portal not reachable** on top and
  shows every value grey - nothing green, nothing red from old data. A condition still open in a current source (a host
  down in vCenter 1) stays Critical even while another source (vCenter 2) is stale.
- **One rule for every status on the page:** green only when the check ran, its source is present and current, and the value is OK.
   - **Fail closed:** unread values show `?`, never `0 %` or OK. A missing source is not current. If one vCenter or ONTAP cluster lacks complete data, that whole area is never green (its criticals and warnings still show).
   - **Not run stays grey:** an incomplete collection (such as SnapMirror or nodes) shows grey "Not on the wall", never "None broken". A seeded fuzz test drops random inputs across every style and card to verify nothing turns green.
   - **Green allow-list:**
      - Host: `connected`, maintenance mode known, and `overallStatus` is green.
      - Watched VM heartbeat: `green` (gray, yellow or missing = unknown).
      - Datastore: `accessible` is true.
      - SnapMirror: `healthy` is true, state is `snapmirrored` or `in_sync`, and lag is within warning threshold.
      - Volume or LUN: `online`.
   - Anything else is unknown (grey). On Lights, hosts sort critical first, then warnings, then the rest; no non-OK item is hidden.
- Nothing is green without a current read: a host whose state vCenter did not say counts as unknown (never up), Storage
  is not on the wall without live ONTAP, and a wall with nothing read yet shows "No current data".
- A live ONTAP read is all or nothing: a collection with an error, without records or with a next page left over counts
  as failed (its check not run, grey), and a state ONTAP did not give is unknown. Each cluster's alerts carry its own
  address (two clusters of one name never mix).
- A source whose latest read failed (error, refused, paused) is not current whatever its last good read; a LATE source
  is never shown beside a green light.
- **An alert clears only when the same object is seen OK** in a fresh read (its source current, the object there and
  passing the allow-list). An object that is no longer in the read, or whose value became unknown, keeps its alert open
  as **last known**: grey, "last seen 14:20", never current and never "cleared". (A deleted object stays so until the
  portal restarts.)

**Set it up:**

1. Attach your existing **VMware vCenter** credential to **Site portal - deploy** (optional, no new account needed).
2. For live storage, also attach the **NetApp ONTAP** credential and set `ontap_clusters`.
3. Keep the read-only **Report database** credential attached for the storage path details.
4. Run **Site portal - deploy**. Logins are stored as podman secrets (`site-portal-vcenter`, `site-portal-ontap`) and passed as `PORTAL_WALL_VCENTER_LOGIN` / `PORTAL_WALL_ONTAP_LOGIN` — never written to files, units, pages, APIs or logs.

| Setting | Default | What it does |
|---|---|---|
| `portal_wall` | `true` | `false` turns the wall page and tab off |
| `portal_wall_vcenter` | `auto` | `false` keeps the vCenter credential out of the portal |
| `portal_wall_ontap` | `auto` | `false` keeps the ONTAP credential out of the portal |
| `vmware_vcenters` / `ontap_clusters` | `[]` | Extra vCenters and ONTAP clusters read live |

### What the wall watches and excludes

- **VM heartbeat and load.** Only powered-on workload VMs qualify. Templates, names beginning with `vCLS-`, and
  vCLS agents identified by `config.managedBy` are outside both checks. The managed-by pairs are
  `com.vmware.vim.eam / cluster-agent` and `VirtualCenter / vcls-entity`.
  The collector remembers each VM by its vCenter object reference. A successful earlier inventory read must have shown
  `guest.toolsRunningStatus=guestToolsRunning` or `guestHeartbeatStatus=green` before a red heartbeat or
  `guestToolsNotRunning` can alert. An unknown heartbeat on a watched VM stays grey. The heartbeat card counts VMs
  with no prior observation or an explicit `guestToolsNotInstalled` as **not watched**. The history (by VM moId) is kept in
  the data volume (`wall-tools-seen.json`): a VM that hangs while the portal restarts stays watched.
- **Host hardware.** The Host hardware light lists hosts with a triggered hardware alarm, red (critical) or yellow
  (warning): vCenter's hardware alarm definitions by whole name (`portal_wall_hw_alarms`), never `overallStatus` (it also
  covers configuration issues and usage alarms). A triggered alarm whose name could not be read leaves the host grey.
- **Datastore capacity.** Every datastore that is not local (`summary.multipleHostAccess=false`) counts for a full alert
  and the fullest gauge. A missing sharing flag makes coverage unknown but the measured fill still alerts. Local datastores
  appear as **local - not watched**, names matching `portal_wall_ds_ignore` (whole-name globs, any case) as
  **portal_wall_ds_ignore - not watched**. Their accessibility check still runs.
- **Volume and LUN state.** ONTAP's `is_svm_root` (9.7+) identifies an SVM root. A returned `is_node_root=true`
  flag or placement on an explicitly marked root aggregate identifies a node root. ONTAP volume `type=ls` identifies a load-sharing DP destination. If a reply uses
  `type=dp`, the wall requires an explicit LS destination type or a SnapMirror LS relationship whose
  `destination.path` matches that exact SVM and volume. A protection flag alone does not identify a load-sharing mirror.
  LUNs inherit the exclusion through `svm.name` and `location.volume.name`. Names such as `vol0` and
  `svm_root_LS_Mirror01` alone never suppress an offline or restricted alert.
  [ONTAP volume fields](https://docs.netapp.com/us-en/ontap-restapi/get-storage-volumes.html)
- **Aggregate capacity.** ONTAP's storage aggregates endpoint returns data aggregates. The wall also excludes records
  explicitly marked `is_root` or `is_root_aggregate` from both rankings and full alerts. A name containing “root”
  has no special meaning.
  [ONTAP aggregate collection](https://docs.netapp.com/us-en/ontap-restapi-9181/storage_aggregates_endpoint_overview.html)
- **SnapMirror.** Broken-off or unhealthy relationships warn. For healthy relationships in a known good state,
  measured `lag_time` above the warning threshold is amber and above the critical threshold is red.
  Missing or invalid lag stays grey and cannot clear an earlier alert.
- **Site exclusions.** Set `portal_wall_exclude` to a dictionary of case-insensitive name globs keyed by
  `vms`, `hosts`, `datastores`, `volumes` or `aggregates`. For example, `{vms: ['lab-*'], datastores: ['scratch-*']}`.
  Matching objects are removed before evaluating conditions and picking the fullest or busiest object.
  The corresponding detail cards list them as **excluded by portal_wall_exclude**.
- **Reading the display.** **Why grey** on tiles and gauges names the source and gives its collector error, read age or
  missing field. The Now strip groups open conditions by kind, shows up to three names and the remaining count,
  and opens the full group on click.

### Thresholds to confirm with each team

The first showing uses these defaults; every one is a setting, and the page's *What the wall watches* shows the values
in force.

| Setting | Default | Meaning | Team |
|---|---|---|---|
| `portal_wall_datastore_warn` / `_crit` | 85 / 95 | a datastore this % used: warning / critical | VMware and Storage |
| `portal_wall_aggr_warn` / `_crit` | 85 / 97 | an aggregate this % used: warning / critical | Storage |
| `portal_wall_high_pct` | 90 | a host's or VM's CPU or memory at this % or more ... | VMware |
| `portal_wall_high_minutes` | 15 | ... for this many minutes: warning (shorter spikes stay off) | VMware |
| `portal_wall_maintenance_expected` | [] | hosts whose maintenance mode is expected (any other: warning) | VMware |
| `portal_wall_planned_reboot` | [] | host globs in a planned/known reboot (excluded from the ESXi unexpected outage card) | VMware |
| `portal_wall_planned_reboot_minutes` | 30 | minutes after a vCenter reboot/maintenance task during which a down host counts as planned | VMware |
| `portal_wall_volume_warn` / `_crit` | 85 / 95 | NetApp ONTAP and SolarWinds volume % used warning / critical limits | Storage |
| `portal_wall_capacity_trend_days` | 7 | lookback window (days) for the Capacity card's Days to full trend | Storage and VMware |
| `portal_wall_vm_heartbeat` | true | watch for loss of previously running Tools on powered-on workload VMs | VMware |
| `portal_wall_exclude` | {} | name globs by object kind | VMware and Storage |
| `portal_wall_ds_ignore` | `['iso', 'isos', 'iso-*', 'iso_*', '*-iso', '*_iso', '*-isos', '*content-library*']` | datastore names outside the capacity watch (whole-name globs) | VMware and Storage |
| `portal_wall_hw_alarms` | vCenter's default hardware alarm names | the triggered alarms (whole names, any case) that light Host hardware | VMware |
| `portal_wall_snapmirror_lag_warn_hours` / `portal_wall_snapmirror_lag_crit_hours` | 24 / 72 | elapsed lag above each threshold | Storage |
| `portal_wall_seconds` | 60 | how often vCenter and ONTAP are read | VMware and Storage |
| `portal_wall_auth_retry_minutes` | 15 | after a refused login, the next try no sooner than this | VMware and Storage |

Use `portal_wall_site_places` to place a site by country code or by longitude and latitude, for example
`{SITA01: DE}` or `{SITA01: [10.4, 51.2]}`. The first group in `portal_wall_site_pattern` identifies the site
of a cluster, host or datastore. The default matches a four-letter, two-digit prefix.

### Wall feedback: how to open it and who sees it

- **Feedback** in the wall's header (hidden in kiosk) opens a short form: the area, one text box (at most 1000
  characters). **Feedback on this card** at the foot of a detail card fills in which card it is about.
- Kept on the portal server (its data volume, `wall-feedback.jsonl`, mode 0600) with the person's card name and the
  time; the newest 5000 are kept. No email. (The portal's report database login is read-only, so it is not there.)
  In the CSV a cell that a spreadsheet would read as a formula (starting with = + - @) starts with a `'`.
- The list: `<portal>/wall/feedback` (e.g. `https://stigman.example.mil/portal/wall/feedback`), newest first, a filter
  by area, **Download CSV**. Its readers see a **Feedback list** link in the wall's header.
- Who: `portal_wall_feedback` (true) turns it on or off. `portal_wall_feedback_groups` - AD groups that see and may use
  the button; empty = everyone who may open the wall. `portal_wall_feedback_readers` - AD groups that may open the list;
  default `portal_approve_groups` (empty: the approvers, `portal_approvers`). Both are checked on the server with the
  same LDAP read as the approvers' groups: the button is hidden and the send refused for others, the list answers 403.
  Groups set but AD not read: nobody (closed). A list given with blank names only is refused by the deploy and, in the
  service, means nobody (never "everyone" or "the approvers").

## What is on and what is off

An available card has a solid border, a bar in the accent colour and a filled **Run**. A card that is off has a grey surface, a dashed border, muted text, a lock chip, its reason on one line, and no Run (only Details); the accent
colour is never used for it. The same grey is used for an approval you cannot decide. The text on both passes WCAG AA, light and dark, in every look.

## Watching a job run

The Jobs page (`/portal/jobs`) lists the jobs the portal started: **My jobs**, or **All jobs** for the approvers. The chips (*Running*,
*Succeeded*, *Failed*, *Other*) and the search (job, job id or who started it) filter the list. The job is on the right.

While a job runs, its page asks the portal every 3 seconds, only while the page is open, and stops when the job ends. The list on the left
is asked again too, while any job in it runs, so each job's turning mark stops when that job ends, whichever ends first (1.79.6). While the
open job runs, its pane and the list come in one answer, so the page asks no more often than before. Your search and status filter stay. A
hidden tab asks nothing; when you come back, the page asks at once. A failed answer, or AAP not giving the job just now, is asked again later.
It shows:

| What | Where it comes from |
|---|---|
| **Now** - *Step 4 of about 12 - Checking free space on web01* | the task AAP is on; our task names are *Area \| what*, so the part after the bar |
| The bar | the step against the task count of the template's last good run; without one, no bar fills and the step is just counted |
| **Hosts** - done, running, failed, unreachable | the host results in the events; *unreachable* is a host that did not answer, *failed* a task that ran and failed |
| **What just happened** | the last 8 events as plain lines, for example *web03 - could not connect*; a failure shows the host, the task and the plain cause only |
| **Steps** (a workflow) | pending, running, done, failed, or *waiting for approval* with who may decide |

At the end the banner says **Succeeded** or **Failed**, with what failed and on which host in one line. Nothing turns on a job that is over:
a host or a step that AAP still lists as running when the job was canceled or failed says *not finished*. The portal asks AAP with its own
token (the browser never talks to AAP), at most 90 times a minute for one person, and only for jobs the person may see. It never shows
the extra variables, a password or a survey answer in this view: a password is *(hidden)* in the answers. Without scripts the page shows the
latest snapshot, and **Refresh** reloads it.

### Job output

**Readable** follows the job in play and task order. Open **ok on N hosts** to see the hosts for a task.
Changed, skipped, retrying, warning and debug message lines stay visible. A **Check** banner identifies a job AAP ran
in Check mode. Its changed results say **would change**. When AAP has published host summaries, **Recap** counts host
outcomes and lists failed hosts first, then unreachable hosts, with each host’s task counts alongside it.

Failed and unreachable lines show the module message, or the first line of stderr or stdout when the message is absent.
The preview fits on one line of up to 160 characters. **more** opens up to 2,000 characters. The readable view omits
variable dumps and censored results and redacts password, secret, token and key assignments before display.

**Raw** opens AAP’s plain-text stdout for the same job, with the same redaction as the readable view (passwords, keys,
tokens, Authorization headers, bearer credentials and private-key blocks; it errs on redacting too much). Both views work without JavaScript. **Refresh** gets another snapshot.
`portal_job_events` sets the recent event window for Readable (default `300`). Set `portal_job_output_emoji: false` to
use text markers such as `[OK]` and `[FAILED]`. With the default `true`, screen readers read the status word beside each emoji.

### Job results

**Results.** A job that ends with an address the portal knows shows it as a button, for example **Open the report →** (the report's page, in a new tab)
or **Open ticket INC0012345 →**. The known results are `site_report_url` (and the other report page keys), the ticket keys, and a short list
(`site_scorecard_url`, `stigman_url`). No other artifact key is shown, and a job with no known result has no *Results* heading.
An address must be http or https with a host and no user name; anything else is not linked.

**What is running turns.** The running icon (the status chip, the host chips, the *Now* line) and the ring in the jobs list turn, and the bar has a
moving stripe. All of it stops under the browser's *reduce motion* setting and in print; `portal_motion` changes that (see the settings table).

**What moves (1.87.0).** The pages move a little, so a change is easy to see:

- On the first load, the filter tiles, the cards and the panes come in one after another, and the counts go up to their number.
- An available card lifts under the pointer or the keyboard. An off card is parked: hatched, an *Off* tab in the corner, its reason with a lock, no *Run*.
- A running job in the list counts its run time each second, from the time AAP started it.
- The job's page has a ring: a workflow's steps (`2/3`; the step it is on counts half), or a job's estimate from its last good run (`40%`).
  A job with no estimate has no ring. The ring moves on from its last fill each time the page asks again.
- A *Now* bar with no estimate has a light that sweeps across it.
- Picking another job, or **Refresh** on the Actions page, shows the shape of what comes while the next page loads.
- Toasts slide in; one that closes by itself (12 s) shows its time left as a line. A count on *Jobs* or *Approvals* bumps when it changes.
- The Run dialog and the Details panel open smoothly.

All of it follows `portal_motion`: `auto` moves unless the system asks for reduced motion, `always` moves anyway, `off` never.
Without scripts nothing of it moves, and print never moves. What is information - the run time, the ring's fill, the off card - is there in every mode.

## Add a job to the portal from AAP

The portal finds its actions in AAP itself. You give its account **Execute** on a template and add a label, and the card appears.
Nothing in `all.yml` is edited and nothing is redeployed.

A card appears only when **both** are true: the portal's account has **Execute** on the template, and the template carries the label
`portal` (`portal_label`). Take either away and the card goes at the next refresh (`portal_discover_seconds`, 60).

1. In AAP, open **Automation Execution > Templates** and open the job template or workflow.
2. Open **Details > Edit**. In **Labels**, type `portal` and press Enter. Save.
3. Optional, the card's group: add the label `portal-area:STIG` (anything after the colon is the group's name). Without it the card is under *Other*.
4. Optional, the approval mark, for a **workflow** with an approval step: add the label `portal-approval`, or list its name in `portal_approval_required`. A job template starts at once, so one marked for approval is left out.
5. Open the template's **Access** tab. Add the portal's account (`svc_site_portal`) with the role **Execute**.
6. Optional, the form: open the **Survey** tab, add questions and switch the survey on. To pick hosts, tick **Prompt on launch** for **Limit**.
7. Open the portal. The card is there, with the template's name as its title and its description as its line.

**The form is the survey.** Each question becomes a field, and the portal checks every answer again before AAP starts the job.

| Survey type | The field | Checked |
|---|---|---|
| Text, Textarea | one line, or a box | required, minimum and maximum length |
| Integer, Float | a number | required, minimum and maximum |
| Multiple choice | one of a list | one of the choices |
| Multi select | ticks | every one a choice |
| Password | masked | required, length; never shown back, never in the log |

- **Limit.** With **Prompt on launch** for **Limit**, the form asks for hosts or groups (the picker below), up to `portal_limit_max` (50) hosts, and sends them as the job's limit: a group goes as its hosts, the ones the portal counted. They are checked against **that template's own inventory**, which the portal's account must be able to read (Platform Auditor is enough); the picker lists that inventory's hosts and groups. At most `portal_inventories_max` (10) distinct inventories are used; a template past that is skipped, said. A workflow's Limit works when every job template step takes a Limit at launch and all steps resolve to **one** inventory (the workflow's own, or one the steps share); an approval step is fine. A nested workflow, a project or inventory sync, a sliced job, a step with a Limit of its own or with a different inventory keeps the workflow off the list, and the reason names the step.
- **What is sent.** Only the survey's own variables. The portal adds nothing else.
- **Who started it.** Optional tip: add a survey question `portal_requested_by` (text, hidden) to see who started it in AAP's job. The portal fills it from the person's card, the field is not shown, and anything posted for it is replaced. The question must be text with a maximum of at least 200, or the template is left out.
- **A password** is masked on the form and never filled in again. The portal's log and the job page show *(hidden)*.

**The host picker.** Every host field is the same: a searchable list of the inventory's hosts **and groups**.

1. Open the list. It has two parts, **Groups (n)** and **Hosts (n)**. A group shows its host count: *linux_prod (42 hosts)*.
2. 1.129.0: **Group** (the drop-down above the search box) lists the inventory's groups as AAP has them now (a synced inventory's
   too; every group, by name). Pick one to see only its hosts: **Pick the whole group (n)** adds the group as one pick, or tick
   single hosts of it. *All hosts and groups* goes back to the whole list.
3. Type to filter (any case, any part of the name; with a group picked, its hosts only). The list shows the first 200 matches, then *N more - type to narrow*.
4. Tick one or many. The picks are chips above the list; the **x** on a chip removes it. **Select all shown (n)** adds the shown ones that fit under the limit.
5. Keyboard: arrows move, Enter or Space ticks, Backspace in the empty box removes the last chip.

The list is read on the server and sent 200 rows at a time: an inventory of thousands of hosts is never sent whole. Without
scripts the plain multi-select has the same two parts (Groups, Hosts).

**Windows jobs (1.129.0).** A found template whose playbook is `playbooks/win_*.yml` (or a workflow whose name starts with
*Windows*) lists only the inventory's **Windows hosts**, and a group there stands for its Windows hosts: the count, the cap and
the job's Limit are the Windows hosts only. A host is Windows by `portal_windows_hosts_from`:

```yaml
portal_windows_hosts_from:
  groups: ["*windows*"]                     # a group whose name matches (globs, any case): its hosts are Windows
  vars:                                     # or a variable: the host's own value, else a group's, else the inventory's
    ansible_connection: [winrm, psrp, ansible.builtin.winrm, ansible.builtin.psrp]
    ansible_shell_type: [powershell, cmd]
```

Only what AAP's API shows counts: group names, and the Variables of hosts, groups and the inventory (a dynamic source's host
variables too; a dotted name reads into a mapping, e.g. `config.guestId: ["*windows*"]`). Settings in the project's
`playbooks/group_vars` are not seen. **Only `portal_windows_hosts_from: {}` turns the filter off** (every host is listed, one muted
line says so; the job's own check skips a host that is not Windows). A rule that matches no host lists **no** host and refuses
the launch: *no host matches the Windows rule (portal_windows_hosts_from) - set it to your inventory's Windows group or variable*.
That is checked again when the job starts: a sync that removed the last Windows match refuses the launch, never sends every host.

The portal reads the inventory as Ansible does (AAP's *inventories/<id>/script/*, one call): a variable counts as the host would
see it - the inventory's, then its groups from the top down (a child group over its parent; at the same depth the higher
`ansible_group_priority`, then the later name),
then the host's own. It is read again **when the job starts**: a host synced into a picked group after the page opened is
checked too. When AAP does not answer that read, the list says so and **Run is refused** (*could not check which hosts are
Windows - try again*); it never falls back to every host.

**A name that is a host's and a group's** (a host `pool`, and a group `pool`) cannot be told apart in a Limit: the picker shows
it greyed out (*also a group's name - cannot be picked*), and the portal refuses it, and a group that holds it. Rename one in
the inventory.

**Many groups.** The portal reads the enabled hosts and all group memberships in one AAP call. Group counts include
hosts in child groups. While the first read runs, the Hosts picker shows *Reading the inventory (the first time can take
a minute)...* and checks every three seconds for up to two minutes. Without scripts, refresh the form to see the list.

**A playbook's own cap (1.129.0).** `portal_limit_max_playbooks` gives a playbook a cap lower than `portal_limit_max`: *Windows -
schedule a restart* and *Windows - cancel a scheduled restart* take `win_restart_max_hosts` (from the template's Variables when set
there, else 50). The picker says it (*at most N (win_restart_max_hosts)*), and the portal checks again when it starts the job;
the playbook checks it a last time.

The finding steps take up to `portal_pick_max_hosts` (50) hosts, with a group counted by its hosts (each finding is its own job). Without scripts the field is a plain multi-select
with the same names, and the form posts itself. The server checks every pick against `portal_inventory`: a typed name that is not a host or group is refused.

**One job for a group.** An action marked `multi_host: true` starts **one** job for a picked group or for several hosts. The built-in *STIG recheck* has the mark. The job's Limit, and its `target` variable, are the hosts they stand for, comma separated, up to `portal_action_max_hosts` (50). The picker says *group · 120 hosts · fits*, or *too big: at most N (portal_action_max_hosts)*, before you submit, and the portal checks again when it starts the job. The finding actions stay one job for each finding.

An action of your own opts in only when its playbook takes such a list: it uses the variable as a host pattern, and its `portal_request_spec` says `{target: {kind: hosts}}` (the check each host is in the job's inventory and is the Limit). A playbook written for one host (`delegate_to: "{{ target }}"`, a file name) must not be marked.

**One job, one id.** A card's address names the template's AAP id (`jt_12`, `wf_7`), so a rename or a new label never moves it onto another
template. If the template (its playbook, variables, survey, Limit prompt or label) changed after the form was opened, Run says *this job changed in AAP - open it again*.

**What is not shown.** A template with a survey type the portal cannot handle, or one that needs an inventory, a credential or a
password at launch, is left out. So is a template with a Limit whose inventory is not `portal_inventory`, a workflow with a Limit (use a job template), and one whose launch settings cannot be read. The deploy lists each one with the reason. A built-in action with the same template name wins:
there is one card, and the deploy says so.

**When AAP does not answer.** A read of AAP that fails for a moment (a time-out, a server error, too many calls), or a list that does not add up
(a page without its rows, fewer rows than AAP counted), is never taken as "the template is gone". The portal keeps the cards and the host list it
had from the last whole read, says so on the page, and asks again in a few seconds. A refusal (403, 404) is an answer: the template is left out. The last whole read is kept for 10 times `portal_discover_seconds` at most.

Discovery checks the template list on each refresh, reads up to eight templates at once, and reuses forms with an unchanged revision and labels for up to 10 minutes, each entry staggered so the re-reads spread out. A workflow step or launch requirement changed without touching the workflow shows within that time; AAP still checks everything at launch.
The first refresh after expiry reads the workflow steps and launch requirements again.
A restart can show the last whole catalog from `PORTAL_DATA/catalog-cache.json` while AAP refreshes in the background. An expired catalog, or one from
another controller, credential or catalog configuration, is not used. The saved forms do not replace the checks made at launch.

**Limits.** A person's page and progress calls to the portal share one limit of 90 a minute (`/jobs`, `/jobs/N`, `/api/jobs/N` and the
progress call each ask AAP). **Refresh** reads AAP once a minute for everyone: a click inside that minute shows *Refreshed N s ago* and the cards
the last read made. Two tabs on one running job count its events once.

**Hosts.** Only enabled hosts of `portal_inventory` can be picked. A host named `all` or `ungrouped` (any case) is never sent in a Limit, because
Ansible reads those names as groups. A Limit is always the list of hosts the portal counted, so a name cannot mean more than one host.

**When AAP refuses a start.** The person sees the status and a short reason of the portal's own (*AAP did not accept the answers*, *the portal's
AAP account may not start it*). AAP's own words can repeat what was typed, so they are not shown. The log keeps them with every answer replaced
by *(answer)*, and not at all when the form has a password.

**Safety.** The account keeps **Execute** and **Organization Auditor** only, never a write role. Approval, the rate limit,
*Running already* and the job pages work as for every other action.

| Setting | Default | What it does |
|---|---|---|
| `portal_label` | `portal` | the label that marks a template (`''` = no discovery) |
| `portal_discover_seconds` | 60 | how long what was found is kept (10 to 3600) |
| `portal_label_area` | `portal-area:` | the start of an area label |
| `portal_label_icon` | `portal-icon:` | prefix for a template's optional card icon label |
| `portal_area_rules` | `[]` | `[{match: "Linux - *", area: Linux}]`: the area of a found template with no area label and no area for its playbook (`*` and `?` only, any case, the first match wins) |
| `portal_label_approval` | `portal-approval` | the approval label |
| `portal_label_alone` | `portal-alone` | 1.92.0: a workflow's step with this label too keeps a card of its own |
| `portal_approval_required` | `[]` | template names marked *Approval* without the label |
| `portal_limit_max` | 50 | the hosts a found template's Limit may stand for (1 to 500) |
| `portal_windows_hosts_from` | groups `*windows*`; vars `ansible_connection` winrm/psrp, `ansible_shell_type` powershell/cmd | 1.129.0: which hosts a Windows job's picker lists (`{}` = every host) |
| `portal_limit_max_playbooks` | restart and cancel: `win_restart_max_hosts` (50) | 1.129.0: `{playbook file: {var, max}}` - a playbook's own cap when lower than `portal_limit_max` |
| `portal_inventories_max` | 10 | the distinct inventories the found templates' Limits are checked against (1 to 50); a template beyond it is skipped, said |
| `portal_action_max_hosts` | 50 | the hosts a built-in action's Limit may stand for (1 to 500) |

### Workflows, not their parts (1.92.0)

The Actions page shows a workflow, not its steps. A job template that carries the label `portal` and is a step of a
workflow on the portal (found in AAP or built in) gets **no card of its own**.

- **A step that is a useful report on its own** (a check people run alone) keeps its card: give it the label
  `portal-alone` (`portal_label_alone`) too.
- **Never alone**, whatever its labels: a template that runs `playbooks/stigman_update.yml` or
  `playbooks/workflow_gate.yml`. They do nothing without a workflow's plan.
- **Why isn't my template here?** says it in one line, *Hidden as workflow steps: N*. Open it for each name and the
  workflow it is a step of.
- **When AAP does not answer for a workflow's steps** (1.110.0), the portal keeps its last full list. With no full list
  yet (just after a start), every job template with the label `portal` and without `portal-alone` is *held back for
  now* until AAP answers. A step never shows as a card of its own.
- **AAP - set up portal actions** never gives the label to a step (a publish pattern that matches one says so and skips it).
  Its **Check** - and **AAP - set up job templates**' - lists each step that carries the label:
  *remove the portal label from X (a step of Y)*. It is said, never removed.

## Add your jobs in bulk

Your jobs are already in AAP. Instead of adding the label `portal` to each one by hand, name them with patterns and let the job
**AAP - set up portal actions** label them and give the portal's account **Execute** on them.

1. In `playbooks/group_vars/all.yml`, list the names. A pattern is a whole name with `*` (any text) and `?` (one character); capitals do not matter.

   ```yaml
   portal_publish_templates:
     - "Site - health *"
     - "Weekly cleanup"
   portal_publish_area:                  # optional: the area (the portal-area: label) of the matches
     "Site - health *": "Health"
   ```

2. Run **AAP - set up portal actions** with **Check** (*Job type: Check*) first. It only reads, and says one line for each template:
   *would label*, *would grant*, *already done* or *skipped* with the reason. A pattern that matches nothing is said too.
3. Read the lines. If a pattern matches more than `portal_publish_max` (50) templates, the job stops with the list and changes nothing, and says the fix: *set portal_publish_max: N (up to 500) and run again*, or narrow the pattern.
4. Run it again without Check. Each match gets the label `portal` (and `portal-area:<area>` when you gave one) and Execute for `portal_setup_portal_user`.
5. Open the portal: the cards appear within `portal_discover_seconds` (a minute), or press **Refresh**.

It never removes anything but one case (1.129.0): a template on `portal_setup_never_published` (default *Windows - trust store
report*, which removes certificates when `check_trust_remove` is true) is never published by a pattern, and its `portal` label is
taken off where an earlier run put it (*label ... remove* in the list). A template that is already in another area keeps its area, and the job says so. A template with no organization is skipped whole, said. Only `*` and `?` are special in a pattern (a `[` is just a `[`). A template this same run makes (from `workflows.yml` or `portal_setup_templates_extra`) is published by the next run. The credential of the job needs
**Admin** on the organization of the templates, as for the rest of this job.

To take a job off the portal, list it the same way and run the job again (Check first):

```yaml
portal_unpublish_templates:
  - "Site - health windows"
```

That removes the label `portal` from the match and nothing else: the roles stay, the area label stays, and nothing is deleted.

## Put a whole organization on the portal

When one organization holds exactly the jobs you want on the portal, name the organization once and match everything in it.

1. In `playbooks/group_vars/all.yml`, set the organization and `["*"]`:

   ```yaml
   portal_publish_organization: "platforms-org"
   portal_publish_templates: ["*"]
   ```

2. Run **AAP - set up portal actions** with **Check** (*Job type: Check*). It only reads.
3. Read the list. It starts with *publish 'organization platforms-org': applies - only the job templates and workflows of this organization are matched (N of them)*, then says *would label* and *would grant* for each one. If more than `portal_publish_max` (50) match, it stops with the list; raise the limit (500 at most) when that is what you want.
4. Run it again without Check, then open the portal and press **Refresh**.

Only the templates and workflows of that organization are matched, for putting on the portal and for taking off. An organization that is not in AAP is an error that names the setting. Leave `portal_publish_organization` as `""` to match any organization again.

## Card titles without renaming

A card shows the template's name. To show another title, say it in `portal_titles` and nothing is renamed in AAP.

```yaml
portal_titles:
  "Our STIG recheck": "STIG - recheck a host"
```

The name must be the AAP name (capitals do not matter). A title is 1 to 80 characters; an empty or longer one stops the deploy, naming `portal_titles`. A label `portal-title:<text>` on the template does the same; when both are there, `portal_titles` wins. Run **Site portal - deploy**, or wait for the next refresh when you used the label.

**Where it is applied.** `portal_publish_*` is applied by the job **AAP - set up portal actions** (Check first, then Run), not by **Site portal - deploy**; the deploy says so in one line when any of them is set. Until that job has run, the cards do not appear, and the panel *Why isn't my template here?* says *Nothing labelled yet* when `portal_publish_organization` is set.

## Use your own template names

The built-in actions (*Recheck this system*, *Import the checklists* and the rest) run templates and workflows named as in
`workflows.yml`. If your site already has its own, point the action at them and nothing is renamed in AAP.

1. In `playbooks/group_vars/all.yml`, give each action your name. The type (job or workflow) stays the action's own.

   ```yaml
   portal_aap_names:
     stig_recheck: "Our STIG recheck"
     ckl_import: {type: workflow, name: "Our checklist import"}     # the type only when it differs
   ```

2. Run **Site portal - deploy**. The summary says, for each one, *stig_recheck points at "Our STIG recheck" - AAP: ok*, or why AAP has no such template.
3. Run **AAP - set up portal actions** to give the portal's account Execute on your templates (it grants by the name you gave).

An action that needs an approval (it is a workflow with an approval step) can be pointed only at a workflow of yours: a job template would start at once while the card says there is an approval, so that is an error. When you point it at your own workflow, the setup job gives the portal's account **Approve** on it as well as Execute, so the approval step must be one you want the portal's approvers to decide. An action name that is not an action is an error naming `portal_aap_names`. So is a name two actions would share. The setup job still makes the
templates of `workflows.yml` under their own names; leave them, or hide the actions you do not use with `portal_actions_off`.

| Setting | Default | What it does |
|---|---|---|
| `portal_publish_templates` | `[]` | name patterns of the jobs and workflows to put on the portal |
| `portal_publish_area` | `{}` | `{pattern: area}`: also the label `portal-area:<area>` |
| `portal_publish_organization` | `""` | an organization's name: only its templates and workflows are matched (`["*"]` = all of them) |
| `portal_publish_max` | 50 | the most one pattern may match (1 to 500); more stops the job, nothing changed |
| `portal_unpublish_templates` | `[]` | name patterns to take off: the label only |
| `portal_titles` | `{}` | `{"AAP name": "Card title"}` (80 characters at most); the label `portal-title:<text>` does the same |
| `portal_aap_names` | `{}` | `{action: "your name"}` or `{action: {type, name}}` for a built-in action |

## The look

In 1.145.0 the portal, ANCC wall views, Operations pages, and report website share the **Look** picker (ordered Contour
looks first, then Metro looks, then remaining looks; Relay removed). Both start with `portal_look` (default
`metro-atlas`). From 1.140.0, portal admins can also change the site's default look live in **Admin -> Appearance**
(`/portal/admin?tab=appearance`) without redeploying: it shows a live preview of all nine looks, stores the chosen
default in the portal data volume (`portal-look.json`) over a CSRF-protected admin-only POST, records who changed it
and when (shown on the Appearance banner and in **Admin -> Activity**), and supports one-step **Undo**. A viewer's own
browser choice (`Look` picker or `?look=KEY`) still takes priority over the site default. Removed or unknown saved,
stored, or configured looks (`relay` included) fall back to the default with one warning (`metro-atlas` for `portal_look`, `atlas` for `report_web_theme`).

Each look has its own shape, on the real data of the page:

| Look | Its shape |
|---|---|
| Contour Atlas | rounded surfaces and plain status tiles with counts |
| Contour Lite | faint contour lines in the header band |
| Metro Atlas | Atlas typography and surfaces with a Metro tile grid |
| Metro Calm | muted tiles with colour on status edges and badges |
| Metro Wall | large numbers and high contrast for room screens |
| Metro Live Tiles | flat colour tiles; the area tiles **turn over** to their worst items (*tiles turn over every 8 s*) |
| Atlas Clean | plain status tiles with counts on a paper-like surface |
| Atlas Night | low-glare dark surfaces for evening shifts |
| Strata Console | square tiles with lamp modules, a **spotlight stage** that steps through the wall's areas, worst first |

**The Ops center section (Actions page).** With the wall on (`portal_wall`), the default `line` mode shows a
clickable status strip. Set `portal_actions_ops_center` to `off` to hide it or `full` to show the wall's
areas in short, in the viewer's look: how many need a look, each area's state in a word and an icon, its main value
against its limit (bands, labelled dashed limit lines and one sentence such as *91% · 6 pts over warn 85 · crit at 97*,
from `portal_wall_aggr_warn` / `_crit`, `portal_wall_datastore_warn` / `_crit` and `portal_wall_high_pct`), and a link
to that area on the wall. It follows the wall's rule: grey when a source is LATE or not current, never green; an area not
on the wall yet stays grey. It reads `/portal/api/wall/summary` every 60 s.

**Cues.** Anything that can be clicked says so (*Open on the wall ›*, *Next ›*), anything that moves says how often
(*spotlight steps every 8 s*, *tiles turn over every 8 s*), and nothing moves when the system asks for reduced motion
(`portal_motion`).

- **The bar** has the portal's pages (*Actions*, *Reports*, *Approvals*), the person's name from the card, the **Look**
  list and the **Auto / Light / Dark** switch. The choices are kept in the browser; Auto / Light / Dark is the same on the report pages.
- **The header** has the site's logo when you set one (see *Your logo* below), else a letter badge.
- **Actions** are cards by area, a heading for each. A card has the action's title and one line, an *Approval* badge where an approver
  decides, and, when the action is off, a muted card that says why.
- **The confirm page** has the values in one card and *What happens* in another. **Run** is the one main button.
- **A job** has its status, where, who and AAP at the top; then the result (*Fixed*, *Still there* or *Not checked*), the
  steps, the hosts and the output.
- **Approvals** are a table with **Approve** and **Deny**. Refused and not-found pages are a card that says why.

The pages run under the same strict content security policy as before: no inline script and no inline style, only the
portal's own files. Nothing is loaded from outside: the looks' fonts (Chakra Petch, Inter, IBM Plex Mono, Figtree, Fira
Code, Barlow Semi Condensed, Chivo Mono, Manrope) are bundled as woff2 files with their SIL Open Font License beside them
(`roles/site_portal_stack/files/static/fonts/`). `static/portal.css` is made from
`roles/site_portal_stack/files/portal.css.in` and the reports' palettes by `scripts/gen_portal_css.py`;
`static/portal-looks.css` from `portal-looks.css.in` by `scripts/gen_portal_looks.py`.

Run **Site portal - deploy** again after you change `report_web_theme`, `portal_look` or `portal_wall_style`.

### The Christmas theme (1.115.0)

The portal's pages get the report website's Christmas theme (lights that twinkle in the bar, a tree after the title, a
stripe under the page's tab, snow in the side margins, Santa's sleigh flying along the lights now and then, a snowman after
the page's title; the **Festive** button with its Lights, Twinkle, Sleigh and Snow switches) -
see *The Christmas theme* in docs/WEB_REPORTS.md. `portal_theme_season` is `report_theme_season` unless you set it
(`none`, `christmas` or `auto`); the look and the parts follow `report_theme_season_style`, `_lights`, `_twinkle`,
`_snow` and `_sleigh` (`8bit` has no sleigh and no snowman). With `portal_motion: off` the sleigh stands still at the
bar's end. Going from page to page does not launch it each time: it flies at most every 4 minutes in a browser. With
`auto` the portal decides on each page, so it starts on Dec 1 and stops after Jan 6 without a restart.
The theme's files are served as `static/festive.css` and `static/festive.js` (the same content security policy).
Run **Site portal - deploy** again after you change these settings.

### Your logo

The header can show your site's logo instead of the letter badge. The image is yours: keep it in your own `.site-local` or `group_vars` area, never in the repository.

1. Name the image on the controller. This one line is enough; a full path is used as it is, and `files/crest.png` means `playbooks/files/crest.png`, the same as `report_logo_file`:

   ```yaml
   portal_logo_src: "{{ playbook_dir }}/../.site-local/logo.png"
   ```

2. Run **Site portal - deploy**. The file is copied to `portal_config_dir/logo.png` (the source's own extension) and the service restarts when the image changes. It is copied only when `portal_logo_src` is set.

To keep the image somewhere else on the portal server, also set `portal_logo` to that path; with no `portal_logo_src`, the file must already be there.

The image is a PNG, JPEG, GIF or WebP file of 1 MB at most, checked by its first bytes (no SVG): the deploy checks the source first and stops with the reason (*2.4 MB, over 1 MB - save a smaller copy, about 200 px wide*), and its summary says *The logo: on* or why not. It is shown at most 40 px tall, with the site title as its alt text,
and served from the portal's own `static/logo` path, so the content security policy is unchanged. A file that is missing or not an image leaves the badge, and the deploy says so.

## The banner and the times

The portal uses the reports' own settings, so its pages and the report pages match:

- **The banner** is the reports' banner: `report_banner` (`auto`: on in the classified enclave), `report_banner_text`
  and `report_banner_color`, with `site_enclave` and `site_enclave_classified_domains` (the portal's server is the host
  held to them). Off: no banner, as on the report pages. Set them once, in `all.yml`.
- **The times** are in `report_time_zone`, 24 h, as the report pages show them: `2026-11-15 20:06 CET`. Empty: UTC,
  `2026-11-15 19:06 UTC`. The log keeps UTC.

Run the deploy again after you change one of them.

## Security

- **The card, through nginx.** The two headers are set by nginx on every request; one the browser sends is replaced.
  The portal is reachable from the proxy's network only.
- **A launch only from the portal's own page.** Run sends a JSON body, the page's token (this person's, 8 hours) and
  the browser's Origin. The Origin must be exactly the portal's own address, `https://` and its name (and port), with
  no path. The body's type must be `application/json` (a `charset` after it is fine). A page of another site cannot
  start anything.
- **Jobs and approvals by person.** A job, its steps and its approval show only to the people *Who may see a job*
  names. Anyone else gets the answer for a job that does not exist.
- **Limits.** A request body of 64 KB at most. At most `portal_launches_per_hour` (20) launches per person an hour.
- **AAP's setting `ALLOW_JINJA_IN_EXTRA_VARS`** must not be *Always*. The default, *Only On Template Definitions*,
  treats launch values as data. The deploy reads it from the portal and warns when it is *Always*. The portal's
  account usually may not read AAP's settings; the deploy then says to check it once by hand: **Settings > Job
  settings > Run Jinja in extra variables**.
- **Pages.** No inline script, `script-src 'self'`, no frames. The report pages under `/portal/reports/` keep their
  own styles.

## Its own nginx

For a server without STIG Manager: `portal_own_nginx: true`. The role then adds `site-portal-nginx`, an nginx
container with TLS and a card's certificate on every request, on a podman network of its own (`site-portal`). It
publishes `portal_port` (443) and opens it in firewalld.

```yaml
portal_own_nginx: true
portal_server_name: portal.yoursite.mil
portal_cert_file: /etc/pki/tls/certs/portal.pem      # the server's certificate, its chain after it
portal_key_file: /etc/pki/tls/private/portal.key     # its key, not encrypted
portal_ca_file: /etc/pki/tls/certs/dod-cas.pem       # the CAs of the cards
portal_crl_file: ""                                  # optional: their revocation list
portal_nginx_image: hub.yoursite.mil/nginx:1.28      # your registry's copy, pinned
```

The three files are paths on the server; the role copies them into `/etc/site-portal/tls`. `/` sends people to
`/portal/`.

## Disk, services and fapolicyd

Three fix buttons and a request text, on the findings of the health checks and the fapolicyd job. Each reads the
finding back from the report job, so the host, the mount, the service and the program come from the finding and never
from the link.

### Clean up (workflow 49)

Use **Clean up** on a Linux `disk_full` finding. Read the plan before you approve. It shows files, size and
age by kind, the estimated use after cleanup, the warning level and up to five big files left (30 second scan).

To keep some kinds out, choose **Approve only some...** on the waiting approval. Tick the kinds to clean
and choose **Deny and plan again**. You need permission to decide the approval and to run **Clean up**.
This denies the old plan and requests a new one in your name. The new plan checks only the ticked kinds
and skips the scan for big files. Nothing is deleted until the whole new plan is approved.
If the site forbids approving your own request, another approver must approve the new plan.

| Filesystem holding the folder | What can go (defaults) | What stays |
|---|---|---|
| `/tmp` or `/var/tmp` | Old tmp files after 10 or 30 days, as in workflow 42 | Sockets and `tmp_cleanup_keep` names |
| `/var` | DNF package cache, crash dumps over 30 days old | Installed packages, containers and databases |
| `/var/log` | Archived journals and rotated logs over 30 days old | Current logs, open log copies, login records and `maillog*` |
| `/var/log/audit` or auditd's log folder | Closed `audit.log.N` copies over 7 days old, oldest first | `audit.log` and open copies |

Only folders on the reported mount count. A shared `/` or `/var` can cover several rows. See
`disk_cleanup_keep` and `disk_cleanup_*_days` to change what stays. No files are truncated.

The plan is valid for 14 days. Cleanup uses the plan time for all age limits, even if approval takes days.
It checks the rules and audit folder again and skips folders outside the plan. It reports failed kinds and bytes
freed. **Fixed** means every kind succeeded and use fell below the warning level.

#### How the job checks audit forwarding

With `disk_cleanup_audit: forwarded` (the default), the job needs one of these routes to another server.
A local address or this host's name does not count. The check cannot confirm delivery of every record.

- **audisp-remote** needs an active remote plugin in `/etc/audit/plugins.d` and a remote server in
  `/etc/audit/audisp-remote.conf`. The job ignores the old `/etc/audisp` folder.
- **rsyslog** must be running. It needs an active `syslog.conf` or `au-syslog.conf` in the default audit
  plugin folder, or one `imfile` input for the exact audit log or `audit.log*` with no separate ruleset.
  A plain `*.*`, `*.info` or `*.debug` rule must send to `@host`, `@@host` or an `omfwd` action with a target.
  Only mail, cron, news, uucp, lpr and ftp may be excluded with `.none`. Conditional rules, named rulesets
  and routes after a stop do not count.
- **Splunk** must be running with a remote server in `outputs.conf` and an enabled monitor for the audit
  folder, its `audit.log` or `audit.log*`, or the containing `/var/log`. Folder paths may end in `/*` or `/...`.
  The job checks system settings and enabled apps. Local settings override defaults within each app.
  A whitelist, blacklist, recursive setting or conflicting disabled monitor for that path rules it out.

If the job cannot verify forwarding for eligible audit copies, it stops before deletion with **SA-DISK-02**.
For any other forwarding setup, use `disk_cleanup_audit: always` only when the site confirms it forwards
by other means. This bypasses the check and can lose the only copy. Use `disk_cleanup_audit: never` to keep
all audit files. After deleting audit copies the job asks auditd to resume logging. It never restarts it.

#### Troubleshooting

##### SA-DISK-01

Nothing is old enough. Check the ages, keep list and open files. Review the biggest files or use **Grow a Linux volume**.

##### SA-DISK-02

Audit forwarding was not found. Check the active plugin and destination or the Splunk monitor. Keep the records
and use **Grow a Linux volume** if you cannot verify forwarding.

##### SA-DISK-03

No cleanup folder is on the mount. Check `df --output=target` for the folders above. Use **Grow a Linux volume**
on the full mount.

##### SA-DISK-04

The job received an internal variable. Remove it from inventory or extra variables and run workflow 49 again.

##### SA-DISK-05

The plan expired, its time is invalid or the audit folder changed. Check the host clock and audit settings,
then run workflow 49 again.

##### SA-DISK-07

Check `disk_cleanup_only`. Use a list with each kind at most once (`tmp`, `dnf`, `journal`, `rotated`, `crash`, `audit`)
or `[]` for every kind. Run workflow 49 again.

##### SA-DISK-08

Refresh **Approvals**. Check that the plan is still waiting, you can decide it and run **Clean up**, and
you chose fewer than all its kinds. For all kinds, use **Approve**.

##### SA-DISK-09

The portal could not confirm the approval in AAP. Check the workflow in AAP and refresh **Approvals**.

##### SA-DISK-10

The plan was denied. Check **Jobs** for a new run. If none started, start **Clean up** again from the finding.

### Restart (workflow 50)

The button is on a `service_down` finding of the Linux or Windows health check. It is not for service watch's containers.

1. **Look:** the service's status and the last 30 log lines (`journalctl`, or the Windows event log). Read only.
2. **Approval.**
3. **Restart:** that one service, and 30 seconds later its status.

A service on `portal_restart_never` is refused in step 1, before anyone is asked. The default list is `sshd`,
`sssd`, `auditd`, `firewalld`, `WinRM`, `Netlogon`, `NTDS` and `DNS`. A service the check found missing is refused too.

### Allow this (workflow 51)

The button is on a `fapolicyd_deny` finding. It uses the path of workflow 36 for that one denial.

1. **Check:** reads what fapolicyd blocks now, and picks the one change for that program and path. It never offers
   `permissive` or another block's change.
2. **Approval:** a person reads that one line. It is a change to a security control: route it through your approval.
3. **Approved:** makes exactly that line, then reads the blocks again.

Fixed means that change is no longer proposed. The denials already in the audit log stay there.

### Space request

The button is on a `disk_full` finding. It writes a request text and sends nothing: no email, no ticket.

```text
Request: more space on web01.example.mil, /var
Now: 93% used (186.0 GiB of 200.0 GiB, 14.0 GiB free). The health check warns at 85% and is critical at 95%.
Growth: about 2.1 GiB a week (over 14.0 days of history), full in about 47.0 days.
```

The growth and the days to full come from the health check's capacity history on the host. Without a day of history
the text says so.

### The templates and workflows

Step 101 (or the job *AAP - set up portal actions*) makes workflows 49, 50 and 51 and ten job templates from
`roles/site_portal_stack/files/workflows.yml`. The *Site portal - open ticket* template gets no ServiceNow credential:
add it by hand only when you set `portal_ticket_mode: live`.

### The settings

| Setting | Default | What it does |
|---|---|---|
| `portal_restart_never` | `sshd`, `sssd`, `auditd`, `firewalld`, `WinRM`, `Netlogon`, `NTDS`, `DNS` | services that are never restarted from here |
| `portal_restart_wait` | 30 | seconds before the status is read after a restart |
| `portal_service_log_lines` | 30 | log lines shown in the look step |
| `portal_service_phase`, `portal_service_os` | `look`, `linux` | set on each of the four templates of workflow 50 |
| `portal_fapolicyd_phase` | `check` | `approved` on the second template of workflow 51 |

## Open ticket

The button on any finding. By default it opens nothing: it shows the ServiceNow incident it would open.

| `portal_ticket_mode` | The button | What the job does |
|---|---|---|
| `dry_run` (the default) | *Ticket (dry run)* | builds the incident and shows it in the job output and the artifact `ticket_draft`. It contacts nothing and needs no credential. |
| `off` | none | refuses to run. Write it in quotes: a bare `off` is read as false in YAML, and that means off too. |
| `live` | *Open ticket* | opens the incident with the *ServiceNow API* credential. |

- **The incident** is the one `roles/servicenow` opens for that finding: short description, description (host, check,
  severity, evidence, who asked, the report job), urgency, impact and a correlation id.
- **The assignment group** is `portal_ticket_groups[<finding kind>]`, else `portal_ticket_group_default`, else
  `servicenow_assignment_group`.
- **One ticket per finding:** with `live`, a finding that already has an open ticket shows that ticket and opens no
  second one. A ticket the health check opened has its own correlation id, so it is not found this way.
- **This site has not approved live tickets.** Leave `portal_ticket_mode` on `dry_run` until it does.

## The report folder and SELinux

The report folder is mounted read-only with the shared label (`portal_reports_mount: ro,z`). A folder that another
container mounts with `:Z` (a private label) gets that label back when that container starts, and the portal then
cannot read it: *Reports* answers *Not found*. Check with `ls -dZ <the folder>`. A label with two categories
(`c123,c456`) is private: mount it with `:z` in that container too, or ask before changing it.

## Settings

Every setting, with its default: [`aap/extra_vars/site_portal_deploy.yml`](../aap/extra_vars/site_portal_deploy.yml)
and [VARIABLES_REFERENCE.md](VARIABLES_REFERENCE.md). The ones you are likely to change:

| Setting | Default | What it does |
|---|---|---|
| `portal_network` | | the podman network of STIG Manager's nginx container (required behind it; it must exist, with DNS) |
| `portal_image` | | your execution environment image (any image with Python 3.8 or later) |
| `portal_pull_images` | false | true = a missing image is pulled; false = the job stops first and names it (an air-gapped host loads it: [ENCLAVES.md](ENCLAVES.md), section 5) |
| `portal_reports_dir` | `/srv/reports` | the folder the report jobs write to, on this server |
| `portal_inventory` | | the AAP inventory an action's host must be in |
| `portal_viewers`, `portal_view_groups` | `[]` | card CNs and AD group names or DNs. Both empty allows any verified card. |
| `portal_access_contact` | `""` | contact to ask for view access |
| `portal_runners`, `portal_run_groups` | `[]` | card CNs and AD groups allowed to run actions. Both run lists empty allows anyone with view access, subject to the action's own `who`. |
| `portal_approvers`, `portal_approve_groups` | `[]` | card CNs and AD groups allowed to approve or deny eligible workflows. |
| `portal_admins`, `portal_admin_groups` | `[]` | card CNs and AD groups allowed to open the Admin page and view only (does not grant run access; use `portal_runners` / `portal_run_groups`). Both empty: nobody may open the Admin page. |
| `portal_actions` | `{}` | the actions; `{}` = the role's `files/actions.yml` |
| `portal_actions_extra`, `portal_actions_off` | `{}`, `[]` | your own actions, and built-in ones to hide (*Adding your own action*) |
| `portal_finding_days`, `portal_finding_jobs`, `portal_pick_max_launches`, `portal_pick_max_hosts` | 7, 5, 10, 50 | *Pick a host, then a finding* |
| `portal_label`, `portal_discover_seconds`, `portal_limit_max` | `portal`, 60, 50 | *Add a job to the portal from AAP* |
| `portal_path` | `/portal/` | the path on nginx |
| `portal_public_url` | `https://<the server>/portal/` | the address people open (said at the end) |
| `portal_allow_self_approval` | false | true = an approver may decide a run they started themselves |
| `portal_launches_per_hour` | 20 | one person's launches in an hour, at most |
| `portal_aap_ui` | AAP's address | the address of AAP's pages, for the *Open in AAP* links |
| `portal_own_nginx` | false | its own nginx (TLS, the cards) instead of STIG Manager's |
| `portal_look` | `metro-atlas` | shared portal, wall, Ops and report look: `atlas`, `contour-lite`, `metro-atlas`, `metro-calm`, `metro-wall`, `metro`, `atlas-clean`, `atlas-night` or `strata` |
| `portal_actions_ops_center` | `line` | Actions page Ops center display: `line` for a clickable strip, `full` for area details, or `off` to hide it |
| `portal_wall_style` | `cockpit` | the wall view when the address names none: `lights`, `cockpit` or `map` |
| `portal_wall_health` | `true` | enable Active Directory health and allow Network health when networking views are enabled |
| `portal_site_map` | `true` | enable the offline Site map page (`/portal/sitemap`, bundled `wall-land.js`) |
| `portal_site_map_coords` | `{}` | coordinates by case-insensitive site code for `/portal/sitemap` |
| `portal_my_access` | `true` | enable the read-only My access page (`/portal/access`) |
| `portal_zero_trust` | `false` | enable the Zero Trust tracker tab (`/portal/zta`; [docs/PORTAL_ZERO_TRUST.md](PORTAL_ZERO_TRUST.md)) |

## When something is wrong

| What you see | What to do |
|---|---|
| The job stops: *Missing credentials ... WITH A TOKEN* | step 2: the AAP credential needs the account's token |
| The job stops: *Set portal_path ... portal_network ...* | step 1: the network of STIG Manager's nginx container, as `podman ps` names it |
| The job stops: *The actions are not right* | the line after it names the action and what is wrong |
| The job says *AAP: NOT REACHED* | the server cannot reach AAP on 443, the token is wrong, or AAP's certificate is not trusted (`update-ca-trust` on the server, then the job again) |
| An action *Off: ... does not take extra variables* | that template: Prompt on launch for Variables (step 2) |
| An action *Off: ... is not there* | the AAP name in the actions file, or the account has no Execute on it |
| `/portal/` says *502 Bad Gateway* | the service is not running (`sudo systemctl status site-portal-app`), or it is on another network than nginx |
| *404 Not Found* for `/portal/` | the lines are not loaded: step 5's `grep -c`, then `nginx -s reload` |
| *Not accepted. No client certificate was accepted* | nginx asked for no card (`ssl_verify_client`), or the browser sent none |
| *You are not on the list of people who may view the portal* | Ask the contact shown to check your card CN or group membership. If the page says AD is unavailable, check the LDAP Bind Account on the deploy template. |
| *Refused: send it from the portal's page* | the page is older than 8 hours, or was opened from another address: reload it |
| A value *holds {{ - braces that start a template are not allowed* | the value holds template braces; take them out |
| *Reports* answers *Not found* | `portal_reports_dir`, or the folder's SELinux label (*The report folder and SELinux*) |
| A fix job stops: *The finding to fix could not be used, so nothing was changed: ...* | the reason follows. *not a report job this fix takes*: the button came from another job's page - `finding_ref_report_playbooks_extra` adds a report of your own. *older than finding_ref_max_age_days* or *did not finish*: run the report again and use its new page. *has no finding*: fixed since, or another host's. |
| *Not started: job N is running this already* | the same action for the same finding is running: follow job N; Run comes back when it ends |
| A workflow ends red at *Workflow gate - has a plan* | the check failed on an error, not on purpose: open the check job for it. Nothing waits for an approval |
| *Not here* (a job, or an action) | the job was not started by the portal, or you are not its starter, an approver or one of the action's people; or there is no such action |

## Site portal - check

Run **`Site portal - check`** (`playbooks/site_portal_check.yml`) before deploying or after manual
nginx changes. It runs all read-only **Before** (`SA-PORTAL-01`..`SA-PORTAL-29`, `SA-PORTAL-49`) and **After**
(`SA-PORTAL-40`..`SA-PORTAL-48`) checks with **zero host mutations** (`changed=0`):

1. Run **`Site portal - check`** on an **existing working site** first to confirm `FAILURES (0)` and
   verify zero false alarms.
2. Run **`Site portal - check`** on the **new site** before `Site portal - deploy` to catch missing
   air-gap images, CA trust, SELinux `:Z` conflicts, AAP token issues, or LDAP/AD problems before
   touching any file.
3. Re-run **`Site portal - check`** after pasting `/etc/site-portal/nginx-portal.conf` in **Way C**
   to verify live routing, mTLS enforcement, AD groups, and reports.

## Three proxy ways and automatic fallback

`Site portal - deploy` (`playbooks/site_portal_deploy.yml`) prints plain-text results directly in
**AAP Job Output** (`<= 100` columns, ANSI-free, failures first), saves an identical `.txt` file on
the host (or controller on read-only/hard-stop runs), and writes an offline HTML copy only when the
portal container is running (`portal_report_html: true`).

Set `portal_proxy_mode` (default `auto`, with `portal_proxy_fallback: true`):

- **Way A (`include`):** backs up `nginx.conf` + existing `site-portal.inc` outside `/etc/nginx/conf.d/`,
  writes `site-portal.inc` into a verified mounted directory, inserts ONE managed `include` line
  in-place (preserving inode) above `location /`, tests `nginx -t` inside the container, reloads,
  and auto-rolls back (`SA-PORTAL-36`) on any failure.
- **Way B (`own_nginx`, or `portal_own_nginx: true`):** deploys `site-portal-nginx` with server
  cert/key, client CA, optional CRL, dedicated `site-portal` network, `nginx -t`, and firewalld port
  (without `--reload`).
- **Way C (`manual`):** deploys `site-portal-app` without modifying existing nginx, writes
  `/etc/site-portal/nginx-portal.conf`, prints exact paste target and line number, and prompts you
  to re-run **`Site portal - check`**.

## Troubleshooting

### LDAP bind refused after password rotation

If Access settings reports **LDAP bind refused**, run **Site portal - refresh LDAP login**.
AAP resolves **LDAP Bind Account** through CyberArk AIM at launch. Schedule the job shortly after
rotation or daily. Use the same portal hosts, `portal_scope` and `portal_ldap_vars` as deploy.

To create the template, map `ldap_bind: LDAP Bind Account` alongside `machine` in
`aap_templates_credentials` and run **AAP - set up job templates**. The first deploy must
already have installed the LDAP secret. Check mode only compares the login.

- **LDAP login unchanged** leaves the service and any hold alone. Check that CyberArk has the
  current password and the account is enabled and unlocked.
- **LDAP login updated - portal restarted (N s)** means Podman replaced only `site-portal-ldap`.
  The container receives it as `PORTAL_LDAP_LOGIN` at startup. The running process cannot reread it.
  If AD refuses the new password, the portal holds again after one attempt.

### Refreshing an expired ACT model key

When the ACT model key expires, update the **ACT model key** credential in AAP and run
**Site portal - refresh ACT key** instead of a full **Site portal - deploy**. It replaces only
`site-portal-act-key`, restarts `site-portal-app.service`, and waits until `/healthz` answers.
Check mode only reads and reports **would update** or **unchanged**. See
[PORTAL_ASK_ACT.md](PORTAL_ASK_ACT.md#when-the-key-expires).

Every failure prints `SA-PORTAL-nn: what - fix. See docs/SITE_PORTAL.md#sa-portal-nn` followed by a
redacted `Cause:` line and `FULL LOG:` path.

### SA-PORTAL-01
**Cause:** Host OS is older than RHEL 8.8+/9.2+, `podman` is `< 4.4` (no Quadlet), or rootless linger is off.  
**Fix:** Upgrade to RHEL 8.8+/9.2+ with Podman `>= 4.4`, and run `loginctl enable-linger <user>` for `portal_scope: user`.

### SA-PORTAL-02
**Cause:** Systemd user/system manager is unreachable or the Quadlet directory is not writable.  
**Fix:** Ensure `become: true` for `portal_scope: system` (or an active user systemd bus for `user`) and writable Quadlet directory.

### SA-PORTAL-03
**Cause:** `portal_image` is not present in Podman's local store and `portal_pull_images` is `false`.  
**Fix:** Run `scripts/airgap-kit-load.sh` or `podman load -i <tar>` and `podman tag` to match `portal_image`.

### SA-PORTAL-04
**Cause:** `portal_nginx_image` is missing locally when Way B (`own_nginx`) is evaluated.  
**Fix:** Load `portal_nginx_image` (`podman load -i`) or set `portal_pull_images: true` on connected hosts.

### SA-PORTAL-05
**Cause:** Free disk space or free inodes under `portal_config_dir`, `/var/lib/containers`, or `portal_backup_dir` is below `portal_min_free_mb`.  
**Fix:** Free disk space or extend the logical volume before deploying.

### SA-PORTAL-06
**Cause:** `/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem` is missing or empty while `portal_trust_host_cas: true`.  
**Fix:** Copy enclave Root, AAP, and DC CA certs into `/etc/pki/ca-trust/source/anchors/` and run `sudo update-ca-trust extract`.

### SA-PORTAL-07
**Cause:** `portal_reports_dir` is not an absolute path, does not exist, or is unreadable.  
**Fix:** Create `portal_reports_dir` (e.g. `/srv/reports`) or set it to match `report_web_dest`.

### SA-PORTAL-08
**Cause:** SELinux context on `portal_reports_dir` shows private MCS categories (`:Z`) conflicting with `portal_reports_mount: ro,z`.  
**Fix:** Change the other container's mount of `portal_reports_dir` from `:Z` to shared `:z` (or `:ro` for NFS with `virt_use_nfs`).

### SA-PORTAL-09
**Cause:** Core setting syntax invalid (`portal_path`, `portal_motion`, `portal_theme_season`, `portal_wall_style`, or `portal_reports_dir`).  
**Fix:** Correct the named variable in `playbooks/group_vars/all.yml` or template Variables.

### SA-PORTAL-10
**Cause:** `portal_actions` / `_extra` / `_off`, `portal_titles`, `portal_area_rules` failed validation, or `portal_inventory` is empty for an `inventory_host` action.  
**Fix:** Fix the reported action/title/rule error and set `portal_inventory` to your AAP inventory name.

### SA-PORTAL-11
**Cause:** `portal_logo_src` (resolved against `playbook_dir`, role `files/`, and repo `files/`) and the deployed `portal_logo` path on the host are missing, exceed 1 MiB, or are not a valid PNG, JPEG, GIF, or WebP file.  
**Fix:** Provide a valid image `<= 1 MiB` in `portal_logo_src` (or pre-stage `portal_logo` on the host) or clear both to use the default badge.

### SA-PORTAL-12
**Cause:** `portal_network` is empty, `podman`/`host`, or does not exist in Podman.  
**Fix:** Set `portal_network` to the custom Podman network of STIG Manager's nginx container.

### SA-PORTAL-13
**Cause:** `portal_network` has DNS disabled (`DNSEnabled: false`) or no IPv4 gateway resolver.  
**Fix:** Use a Podman network created with DNS enabled so nginx resolves `site-portal-app` by name.

### SA-PORTAL-14
**Cause:** No running nginx container publishing 443 (`portal_nginx_container`) or host `nginx.service` was found for Way A.  
**Fix:** Start STIG Manager's nginx container, set `portal_nginx_container`, or let `auto` fall back to Way B/C.

### SA-PORTAL-15
**Cause:** Existing nginx config (including `include` files and `nginx -T`) did not confirm `ssl_client_certificate`, `ssl_verify_client on|optional`, or `location /` in the server block serving `portal_path` (advisory `warn` unless Way A is forced and the file is unwritable).  
**Fix:** Verify `ssl_verify_client on|optional` in the active nginx server block or keep your existing `/portal/` proxy / use Way B.

### SA-PORTAL-16
**Cause:** Existing nginx mounts only a single `.conf` file (no mounted snippet directory) so `site-portal.inc` cannot be read inside the container.  
**Fix:** Mount a config/snippet directory in STIG Manager's nginx or let `auto` fall back to Way B or Way C.

### SA-PORTAL-17
**Cause:** Existing `nginx.conf` has both a managed Way A block and a conflicting unmanaged `portal_path` block.  
**Fix:** Remove the duplicate `location /portal/` block or change `portal_path`.

### SA-PORTAL-18
**Cause:** Informational notice: `nginx.conf` carries `# Managed by Ansible (stigman_stack)`.  
**Fix:** After running `STIG Manager - deploy` in the future, re-run `Site portal - deploy` to re-insert the Way A include.

### SA-PORTAL-19
**Cause:** Baseline `nginx -t` failed before any portal edit.  
**Fix:** Fix the pre-existing syntax error in `nginx.conf` before running Way A.

### SA-PORTAL-20
**Cause:** One or more Way B TLS files (`portal_cert_file`, `portal_key_file`, `portal_ca_file`, `portal_crl_file`) are missing or unreadable.  
**Fix:** Stage valid PEM files on the target host and set their variables.

### SA-PORTAL-21
**Cause:** Way B private key is passphrase-encrypted, has permissions looser than `0640`, or does not match `portal_cert_file`.  
**Fix:** Use an unencrypted `0640` PEM private key matching the server certificate's public key.

### SA-PORTAL-22
**Cause:** Way B server certificate is invalid PEM, expired, or its SAN/CN does not cover `portal_server_name`.  
**Fix:** Replace `portal_cert_file` with a valid leaf-first PEM chain matching `portal_server_name`.

### SA-PORTAL-23
**Cause:** Way B `portal_ca_file` is invalid PEM, `portal_verify_depth` is outside `1..10`, or `portal_crl_file` is invalid/expired.  
**Fix:** Supply a valid client CA PEM bundle, keep `portal_verify_depth` in `1..10`, and refresh or clear `portal_crl_file`.

### SA-PORTAL-24
**Cause:** Way B `portal_port` is already bound on the host or `firewalld` is unavailable.  
**Fix:** Pick a free `portal_port` (e.g. `8443`) or use Way A/C behind existing nginx on `443`.

### SA-PORTAL-25
**Cause:** AAP URL/token is missing, `/api/controller/v2/me/` returned 401/403, or AAP's TLS cert is untrusted.  
**Fix:** Attach the *Red Hat Ansible Automation Platform* credential with a valid OAuth token for `svc_site_portal` and trust AAP's CA.

### SA-PORTAL-26
**Cause:** Access lists (`portal_viewers`/`runners`/`approvers`/`admins` or `*_groups`) conflict with pre-1.133.0 aliases or contain blank/non-string entries.  
**Fix:** Remove conflicting old/new aliases and ensure every access list contains only non-blank strings.

### SA-PORTAL-27
**Cause:** `portal_ad_card_matches` contains `*`/`?` wildcards, unsupported attributes/forms, or conflicts with `portal_ad_card_attribute`/`_match`.  
**Fix:** Use only the 5 permitted exact forms (`userPrincipalName {edipi}@mil`, `{edipi}{digits6}@mil`; `sAMAccountName {edipi}.ctr/.civ/.mil`).

### SA-PORTAL-28
**Cause:** AD `*_groups` are configured but LDAP Bind Account is missing, bind was refused (stopped after 1 attempt to prevent lockout), a group name is ambiguous/missing under `portal_ldap_group_base` (or legacy `portal_ldap_base` / domain root), a configured `portal_ldap_user_base` is missing/unreadable, or LDAPS could not be tested from the preflight host (reported as a non-blocking warning and verified via `SA-PORTAL-47` after deploy).  
**Fix:** Attach *LDAP Bind Account*, trust the DC CA, single-quote `'CORP\Group'`, keep `portal_ldap_group_base` empty (or include the group OU while scoping cards with `portal_ldap_user_base`), or use the exact group DN on duplicate CNs.

### SA-PORTAL-29
**Cause:** Optional feeds preflight failed (wall `warn >= crit` thresholds, multi-host wall, SWIS, or Report DB check).  
**Fix:** Ensure every `warn` threshold is strictly less than `crit`, disable `portal_wall` on secondary portal hosts, and use a read-only Report DB account.

### SA-PORTAL-30
**Cause:** Writing `/etc/site-portal` app files, `trust.pem`, `settings.json`, or `actions.json` failed.  
**Fix:** Verify root/sudo permissions and free space under `portal_config_dir`.

### SA-PORTAL-31
**Cause:** Creating or replacing a Podman secret via stdin failed.  
**Fix:** Inspect `podman secret ls` and ensure Podman `>= 4.4` is healthy.

### SA-PORTAL-32
**Cause:** Writing Quadlet units or starting `site-portal-app.service` failed.  
**Fix:** Run `journalctl -u site-portal-app -n 50` and `systemctl status site-portal-app`.

### SA-PORTAL-33
**Cause:** Way A backup verification, `site-portal.inc` write, inode preservation, or container visibility failed (auto-rollback triggered).  
**Fix:** Check directory bind mounts and SELinux labels on the nginx container, or use Way B/C.

### SA-PORTAL-34
**Cause:** `nginx -t` failed inside the existing nginx container after Way A inserted the include line (auto-rollback triggered).  
**Fix:** Check SELinux label (`:z` / `:ro`) and syntax in `Cause:`, or deploy with Way B (`own_nginx`).

### SA-PORTAL-35
**Cause:** `nginx -s reload` or post-reload STIG Manager `/` parity check failed after Way A (auto-rollback triggered).  
**Fix:** Inspect the nginx container error log before retrying, or fall back to Way B/C.

### SA-PORTAL-36
**Cause:** Automatic Way A rollback failed while restoring `nginx.conf.bak` or reloading nginx.  
**Fix:** Immediately run the manual in-place `cp` restore command from `portal_backup_dir/<run_id>/nginx.conf.bak` (never `mv`).

### SA-PORTAL-37
**Cause:** Way B `site-portal-nginx` container failed `nginx -t`, service start, or firewalld configuration.  
**Fix:** Inspect `journalctl -u site-portal-nginx -n 50`, `podman exec site-portal-nginx nginx -t`, and `firewall-cmd --list-ports`.

### SA-PORTAL-38
**Cause:** Writing Way C `/etc/site-portal/nginx-portal.conf` failed.  
**Fix:** Check permissions and free space under `portal_config_dir`.

### SA-PORTAL-39
**Cause:** Writing `portal_backup_dir/<run_id>/manifest.json` failed.  
**Fix:** Ensure `portal_backup_dir` is writable by the deploy user.

### SA-PORTAL-40
**Cause:** `http://127.0.0.1:8080/healthz` inside `site-portal-app` did not return HTTP 200.  
**Fix:** Inspect `journalctl -u site-portal-app -n 50` and `podman ps -a --filter name=site-portal`.
Since 1.179.2 the deploy waits for the restarted app (up to `portal_ready_retries` x `portal_ready_delay`, 2 min) before these checks; before that, a slow start failed 40, 42 (HTTP 502) and 48 on a working portal.

### SA-PORTAL-41
**Cause:** HTTPS request to `portal_public_url` failed TLS trust, Podman DNS resolution, or proxy routing.  
**Fix:** In Way A/B check `portal_network` DNS and `nginx -T`; in Way C paste `/etc/site-portal/nginx-portal.conf`, reload nginx, and re-run `Site portal - check`.

### SA-PORTAL-42
**Cause:** Unauthenticated HTTPS request without a client certificate returned HTTP 200 instead of 400/403 or TLS handshake rejection.  
**Fix:** Ensure `ssl_verify_client on` (or `optional` with `X-SSL-Client-Verify` header overwrite) is active on the proxy `server {}` block.

### SA-PORTAL-43
**Cause:** Existing STIG Manager `/` HTTP status changed after proxy wiring.  
**Fix:** Verify `location /portal/` sits cleanly above `location /` in `nginx -T` without modifying STIG Manager's proxy block.

### SA-PORTAL-44
**Cause:** `start.sh --aap-check` inside `site-portal-app` failed to reach AAP or authenticate `svc_site_portal`.  
**Fix:** Check outbound TCP 443 from the container to AAP, CA trust in `trust.pem`, and OAuth token validity.

### SA-PORTAL-45
**Cause:** AAP `ALLOW_JINJA_IN_EXTRA_VARS` is set to `always`.  
**Fix:** In AAP go to **Settings > Job settings > Run Jinja in extra variables** and set it to **Only On Template Definitions** (`template`) or **Never**.

### SA-PORTAL-46
**Cause:** `svc_site_portal` lacks Organization Auditor (or System Auditor) while picker actions use `report_job`/`finding_id`.  
**Fix:** Grant **Auditor** on the report organization to `svc_site_portal` (or run `AAP - set up portal actions` with `portal_setup_portal_auditor: true`).

### SA-PORTAL-47
**Cause:** Live AD groups verification inside `site-portal-app` reported a failure (`ok: false`), a stale reader cache (`age >= ttl` or `fresh: false`), a mismatch between the running portal's AD group list (`configured_groups`) and the deployment's configured `*_groups`, or one or more configured `*_groups` not found in AD (`missing_groups`). `SA-PORTAL-47` passes only when the cache is younger than its TTL, the reader's group list matches the deployment's, and every configured group was found; it is skipped when no `*_groups` are configured.  
**Fix:** Inspect `journalctl -u site-portal-app | grep -i ad` and `/healthz` (`ad_groups`), fix the LDAP bind credential, CA trust, or missing/changed group names in `playbooks/group_vars/all.yml`, and re-run `Site portal - deploy`.

### SA-PORTAL-48
**Cause:** `/static/portal.css`, `/reports/`, or `/wall` inside `site-portal-app` failed to load (e.g., SELinux `:Z` denial or missing reports dir).  
**Fix:** Verify `portal_reports_dir` permissions, shared `:z` SELinux context, and `site-portal-app` logs.

### SA-PORTAL-49

| Warning | How to check | Fix |
| --- | --- | --- |
| Hand-written portal block may reject Zero Trust uploads with HTTP 413. | In the reported file, check the exact locations for `/portal/api/zta/import/preview` and `/portal/api/zta/import/apply` and the body limit in `location /portal/`. | Set `client_max_body_size 25m;` in the portal block and use the exact import locations from `portal-location.conf.j2`. For a single-file nginx.conf mount, run `podman restart <container>` after editing. Verify the running configuration with `podman exec <container> nginx -T`. |

### SA-PORTAL-50

A SnapMirror history link contains an invalid run ID, the run has expired, or the portal could not read the report database. Select a saved day and time or use **Back to now**. For a database read error, check the portal log and the **Report database** reader credential on **Site portal - deploy**.

### SA-PORTAL-51

AD could not tie the selected account to one card. Check the AD connection and search again by the ten-digit EDIPI. Pick the matching card account. If the number is missing or conflicting, ask the directory team to correct it and try again.

## ANCC & Operations unified portal (1.144.0)

In 1.144.0, the portal top bar consolidates ops and infrastructure pages under two remembered dropdown tabs (alongside `Actions`, `Jobs`, `Reports`, `Approvals`, `My access`, and `Admin`):

1. **ANCC (`portal_wall_title`)** remembers your last view across **Ops board**, **Network**, **Active Directory**, **Site map**, **VMware / ESXi**, and **Capacity**. **VI & NetApp Ops** opens the Operations dashboard at `/portal/ops`. The **Report nodes down** button opens the live down-node list.
2. **Operations (`portal_operations: true`)**: remembers your last Operations page across **NetApp** (`/portal/netapp`, adding a `Used by` datastore + protocol column and row checkboxes / toolbar **`Share to Teams`**), **ESXi / VMware** (`/portal/esxi`, report-by-server hosts -> `▸ N datastores` -> `▸ N VMs` with `Backed by` and **`Expand…`** for matched backing volumes/LUNs), and **Active Directory** (`/portal/ad`). Every Operations page and Network & AD health uses the unified **`Share to Teams`** control (picture card + text together) with automatic **Save picture** / **Select text** copy fallbacks when clipboard access is denied, missing `ClipboardItem`, or over plain HTTP.
   - **Matching rules:** NFS matches datastore `remoteHost` / `remoteHostNames` + `remotePath` against ONTAP SVM data LIF IP + volume `nas.path`; VMFS matches extent `naa.600a0980...` against ONTAP LUN `serial_number`; unmatched datastores stay grey **`not matched`** with a short reason.
   - **Expand…** on both NetApp and ESXi opens `NetApp - expand a volume` (`playbooks/ontap_volume_expand.yml`) with `choice` and **Job type Check** preselected (greyed with reason when unmatched, aggregate exceeds `portal_wall_aggr_crit`, or user lacks run/approve role). Missing or stale feeds always render grey **`not read`**, never green.

### Settings (1.144.0)

- `portal_wall_view` defaults to `opsboard`. Other supported values are `network`, `ad`, `health`, `sitemap`, `vmware`, and `capacity`. Legacy Lights retains its redirect notice.
- `portal_operations`: enable the Operations dropdown tab and `/portal/esxi` page (`true | false`; default `true`).

### Settings (1.147.0)

- `portal_wall_service_from`: how nodes map into ANCC Ops board rows (`"group:<glob>"` or `"property:<name>"`; default `"group:svc_*"`). Matching group prefixes are stripped for display labels, `os_*` OS groups are ignored, `MAPS-<GUID>` map groups are hidden, and nodes without a match appear under **Service Unknown**. The Ops board groups classified network devices under **Network equipment**.
- `portal_wall_site_from`: how nodes map into ANCC Ops board site codes (`"group:<glob>"` or `"property:<name>"`; default `"group:loc_*"`). Matching prefixes are stripped for column labels and unmatched nodes appear in the trailing **`??`** column.
- `portal_wall_service_priority`: mapping of service name or raw group/property value to priority tier `1`, `2`, or `3` (default `3` when unset). Groups Ops board rows into **PRI 1**, **PRI 2**, **PRI 3**, and unassigned/unknown tiers.

### Settings & Service Rules (1.148.0)

The Ops board matrix and Site map resolve sites and services from hostnames and SolarWinds groups as follows:

- **Site code (`site_code_of`):** Characters 3–6 of the short hostname (domain stripped, lowercased, matching two letters + two digits, e.g., `ntxa01ansbcmv01.corp.example.mil` -> `xa01`). Non-site-coded legacy hostnames fall back to `portal_wall_site_from` (`group:loc_*`), or `??`.
- **Site column/card order (`portal_wall_site_order`):** Ordered list of exact site codes or prefixes (default `[]`); remaining sites follow A–Z with `??` last.
- **Explicit host globs (`portal_wall_service_hosts`, 1.148.4):** Checked **first** (before hostname tokens and `svc_*` groups), case-insensitive, longest/most specific glob wins. Maps a node-name glob to a service name string or `{name, pri}` (for example `"*xa01cmv07*": "STIG Manager"` or `"*xa01db01*": {name: "Database", pri: 1}` for old-style names with no service letters). Matched nodes are tagged **`from portal_wall_service_hosts`** in drawers and detail views.
- **New hostnames (char 2 in `p`, `t`, `d`):** Letters after char 6 before digits split into `<service> + <3-letter type>` when longer than 3 characters (for example `ntxa01ansbcmv01` -> `ansb`/`cmv`, `npxb02dbsedbv01` -> `dbse`/`dbv`). The service name is the longest key in `portal_wall_service_names` that `<service>` starts with (`{name, pri}`), falling back to an exact match when a 4-letter token omits a type suffix.
  - Defaults in `portal_wall_service_names`: `adir` -> `Active Directory` (`pri: 1`), `dbse` -> `Database` (`pri: 1`), `dbv` -> `Database` (`pri: 1`), `vmp` -> `Virtual Infrastructure` (`pri: 1`), `vcv` -> `Virtual Infrastructure` (`pri: 1`), `dsc` -> `NetApp` (`pri: 1`), `acas` -> `ACAS` (`pri: 2`), `iav` -> `ACAS` (`pri: 2`), `nmv` -> `Network Management` (`pri: 2`), `ansb` -> `Ansible` (`pri: 2`), `crfs` -> `CRFS` (`pri: 3`).
- **Old hostnames (char 2 = `a`, e.g. `naxa01cmv07`):** Unless matched by `portal_wall_service_hosts`, service comes from the node's SolarWinds `svc_*` group (`portal_wall_service_from`) and is tagged **`from SolarWinds group`** in the node details.
- **Unmatched nodes (non-network):** Grouped under **`Unassigned (<letters>)`** so missing prefix rules are visible without hiding nodes.
- **Priority sorting:** Service lists group P1, P2, then P3. Within a priority, the Ops board sorts A–Z.
- **Safety invariants:** ESXi hosts, vCenter appliances (`vcv`), and `vmp` hypervisors land in **Virtual Infrastructure** (P1) and are never classified or drawn as VMs. Stale, unknown, or truncated feeds/polls are never green; confirmed-down always wins.
- **Active Directory** map sites and site-by-site grid headers open a drawer with each DC’s name, state, last replication, lag, and failing partners. **Site map** has Natural Earth callouts, an ordered **All Sites** grid, and a **WAN Pair Matrix**.

### ANCC Ops board (1.149.0)

The **Ops board** view (`?view=opsboard`, default ANCC view replacing Lights in the wall tab bar and portal **ANCC** menu) combines a compact `Service × Area` status matrix with header health/count summaries and live SolarWinds alert and hardware temperature tables:

- **Header:** Live **Down** / **Not up** node counts (evaluated via `SAWallFresh`), an **AD Health** panel linking directly to the Active Directory view, and a greyed **Network · Coming later** chip when `portal_wall_network_views: false` (or live Network status when enabled).
- **Cells switch (`Cells:`):** `Squares` (default) | `Dots` | `Counts` | `Hexagons`, remembered per viewer in `localStorage` (`sa.ancc.opsboard.cells`).
- **Matrix (`PRI | Service | Area...`):** Services resolve via `resolve_node_service_site` and `svc_` folding and sort strictly by priority (**1 Critical**, **2 Mission Essential**, **3 Supporting**, then others) and A–Z. Cells aggregate through `evaluate_members` / `SAWallFresh` (green up, yellow warn, red down, grey stale/unknown/unmanaged, blank when empty; stale is never green). Click a cell to open its node drawer with downtime and unmanaged durations.
- **Right side:** `Updated` UTC timestamp, `View Alerts` / `View Nodes` toggle, `Owner` and `Status` filters, priority legend, sortable tables (**Node Down Alerts & Time in State**, **Other Alerts & Time in State**, **Acknowledged Alerts & Time in State**) read from `Orion.AlertActive` / `Orion.AlertObjects` / `Orion.AlertConfigurations`, and **Device Temperatures (last hour)** Min/Avg/Max read from `Orion.HardwareHealth`. Each optional SWIS read reports `Not read` with its reason on failure or `none` when empty — never fake data.
- **Settings:**
  - `portal_ops_board_area`: `country` (default: first 2 letters of the site code, upper case, e.g. `XA`, `XB`, `XC`) or `site` (one column per site code); unmatched nodes fall in `??`, ordered by `portal_wall_site_order` prefix match then A–Z.
  - `portal_ops_board_owner_property`: SolarWinds node custom property shown as `Owner` on the Ops board (default `Owner`; empty string `""` hides the `Owner` column and filter).
- **Network equipment classification (1.149.0):** A single shared classifier (`wall_model.classify_network_equipment`) used across **Ops board**, **Site map**, and **Share to Teams** scores weighted evidence from SolarWinds (`Vendor`, `MachineType`, optional `SysObjectID` enterprise number, optional `ObjectSubType`/`NodeType`, interface count, `net_` groups, hostname tokens) against hard negative evidence (vCenter VMs, ESXi hosts, AD computer objects, and Windows/Linux OS in SolarWinds — never network equipment unless forced). Classified devices are grouped into one **Network equipment** band (by device class: `Switch`, `Router`, `Firewall`, `Load balancer`, `Wireless`, `Power (UPS/PDU)`, `Out-of-band / console`, `Network appliance`, `Other network`, collapsed by default, count chips, worst-first) and never appear inside any service even if a `svc_` group or name token matches; drawers show `classified as network equipment: <reasons>`. Low-score nodes stay in their current service and are listed in a compact **Maybe network (check)** strip with reasons.
  - `portal_wall_network_force`: `[]` — list of node name globs always classified as network equipment.
  - `portal_wall_network_never`: `[]` — list of node name globs never classified as network equipment.
  - `portal_wall_network_class`: `{}` — mapping of node name glob to device class (`Switch`, `Router`, `Firewall`, `Load balancer`, `Wireless`, `Power (UPS/PDU)`, `Out-of-band / console`, `Network appliance`, `Other network`).

### Operations — the VI & NetApp page (1.189.0)

Open **Overview** for current problems, **VMware** or **NetApp** for inventory, and **Right-sizing** for VM recommendations. The [VI & NetApp monitoring SOP](VI_MONITORING_SOP.md) explains the terms, daily checks, storage links and team controls.

**Overview, from the top**

1. **Headline** - one sentence: is action needed, for what, and what was not read. A feed that was not read is never shown as OK.
2. **Gauges** - *VMware:* hosts up, room for a failure (clusters that can lose one host), busiest cluster, fullest datastore. *NetApp:* fullest aggregate, NetApp disks, takeover ready, copies on time (SnapMirror). Each shows the worst value or how many are fine. The thin outer band marks the limits: green, amber from the warning limit, red from the critical limit. A grey piece was not read. Click a gauge to open what is behind it. A site without VMware or without NetApp gets one full-width strip.
3. **Needs attention (left) and Pinned (right, 1.194.0)** - *Needs attention* groups similar **causes**, worst first (what it hits and next step stay inside **Details**). Volumes at or over their warning limit roll into one row with per-center counts, the three fullest, and **Show all N** (opens the NetApp tab filtered). Banner and tab counts exclude acknowledged problems at every priority. *Pinned* shows up to 8 team-shared aggregates, volumes or datastores, then a fold (max 40, stored in `/data/ops-pins.json`). Drag or press **Arrange** for up/down and **Unpin**; **Undo** lasts 6 seconds. Unread clusters stay grey with their last value; removed items show **Not found** with the last seen date and value. People without the **Pin** right see the pins and a quiet line naming who to ask.
4. **Center cards** - VMware, NetApp and the worst thing at each center, below the main grid. Click one to see only that center.

**Needs attention actions (1.204.0).** Open a group to see its members. With **Hide** access, **Acknowledge** a row or group and optionally add a note of up to 60 characters. Everyone sees who, when and the note. Acknowledged problems stay visible under **Being worked** and leave active counts, including center cards and TV. Undo an acknowledgement to return the row to the open list. There is no timer. It ends when a fresh, complete read confirms the problem has cleared, or when the problem rises in priority, gets at least two percentage points fuller or gains group members of the same priority and read status.

**Always shown.** Acknowledge a down host, unreachable datastore, volume that is offline, restricted or in error, failed disk with low spares, node unable to take over, HA off, vCenter service fault or anything marked **Not read**. Existing hides and rules leave these findings visible. Hiding or ignoring a broken-off copy requires an end date within 30 days.

**More hide choices.** Pick a SnapMirror copy, a volume's snapshot finding, a host's load, certificate or unmanaged findings, or a VM. Snapshot reserve and volume capacity have separate acknowledgements. Hiding a snapshot finding leaves the volume counted. Hiding host findings keeps the host in VMware. Copy totals exclude hidden and ignored copies. Rules can cover load-sharing copies of one SVM root, copies between two centers, snapshot findings on an SVM, hosts in one cluster or VM names starting with the same text. **Hide all like this** needs at least two eligible rows. For volumes it uses a name prefix.

**Hidden and ignored (1.199.0).** Open the count above any tab to check the team list, rules and history. **Hide** removes an object from the lists. **Ignore** keeps it grey. Both exclude its problems from VI & NetApp, TV and To fix. Reports, e-mail, collectors and equipment stay unchanged. Pick a reason and check the preview before saving. An end date includes that whole day in Berlin. A critical object returns by default. If you turn that off, check the red critical count, even on TV.

Hiding an aggregate includes its volumes. Ignoring just the aggregate keeps the volumes counted. An aggregate rule covers both. Volume choices include LUNs unless a LUN has its own choice. SVM rules match the exact name across clusters. Name starts are literal and case-sensitive. The first matching rule wins. Use **Bring back only this one** for an exception that ends with its source. Pins take priority over Hide and group rules. **Unpin and hide** requires both rights. If unpin succeeds and Hide fails, the object stays unpinned and shown. Check the list before trying again.

Back up `/data/ops-hide.json` with the portal data volume. It holds up to 5,000 direct choices including exceptions, 5,000 acknowledgements and 100 rules. History keeps the latest 10,000 changes for up to 90 days. When an ID disappears, check **Not read** for a failed source or **Not found** after a good read. A rename can need a new choice.

**NetApp tab (1.194.0).** Opens with one **Aggregates and volumes** list: volumes at or over a limit first (first 10, then a fold), then all aggregates with their remaining volumes. Search, filter by center, aggregate, SVM or state (`#netapp/list/<filters>`; **Back** works), tick several rows and press **Pin N to overview**. Every aggregate, volume and datastore row (and its detail panel) has **Pin / Pinned**.

**TV view pins (1.194.0).** The TV view shows up to 8 pins (worst first, the rest counted) and never shows pin buttons.

**A few clicks at most.** A row, gauge or object opens a side panel: what it means, what to check first, what to do then and who must agree, the picture *aggregate → volume → datastore → VMs* and the details (Pin / Pinned for aggregates, volumes and datastores, Share to Teams, Useful / Wrong / Noisy, Ask ACT). **Esc**, **Back** or the **Overview** link in the panel returns to the main page. The address (`#overview`, `#vmware`, `#netapp`, `#netapp/list/<filters>`, `#tab/kind/id`) can be sent to a colleague and opens the same panel; `#whatbreaks` still opens.

**Help** lists how to read the page, what the states mean and links to both guides. **Guide** shows or hides the explanations. A word with a small **?** explains itself.

| State | Meaning |
|---|---|
| **Critical** (red) | Down, or about to be |
| **Warning** (amber) | Nothing is down yet; plan it this week |
| **Housekeeping** (violet) | Small things that can wait |
| **OK** (green) | Read, and inside its limits |
| **Not read** (grey) | No fresh data. It does not mean OK |
| **None here** (dash) | This center has no VMware or no NetApp |

**TV view.** The **TV view** button on the page (`/portal/ops?wall=1`; the older `?tv=1` works too) shows the same headline, gauges, centers and top problems on one 1920x1080 screen without scrolling. It has no buttons to press apart from **Exit TV view** and refreshes itself. The separate **Ops wall** page is gone (1.189.1): **VI & NetApp** is the one page, and old `/portal/wall` links open it. In **Admin > Access** the old *Ops wall* row is now **Monitoring data**, listed last under **Data rights** (1.196.0): it opens no page, only the live wall data (`/api/wall*`), the network details in the job forms and the wall feedback list. People who had only that right need **VI & NetApp**.

**Reports links.** Viewers with **Reports** access see **VMware reports** and **NetApp reports** in the page and gauge heads when the published index has a matching area. Each link opens the first area listing a matching report, including custom tabs, at `/portal/reports/#area=<slug>`. Older indexes use tab labels. The area opens and is highlighted briefly (no animation under reduced motion). Each report checks access when opened.

**Refresh.** Every 45 seconds only the changed parts are replaced: scroll position, open panels, folds and keyboard focus stay. If a refresh fails, the page keeps the old values and says so in the headline.

**Where the old controls went:** center filter, pause / refresh now, *Group by*, share and the feedback log are in **More** (top right). Old per-browser pins (**Pin** on problem rows, **Pinned rows on top**) are replaced in 1.194.0 by team-shared pins on aggregates, volumes and datastores. Version drift, certificates, orphaned VMs, host alarms, unmanaged and maintenance hosts are in **VMware → Fleet checks**; disks, EMS, latency and versions in the **NetApp** tab. The tiles, the *What breaks* tab and TV Mode are gone: the gauges, the chain picture in each panel and the TV view replace them.

No new settings. The limits are the existing ones (`vm_datastore_warn_pct` / `_crit_pct`, `ontap_*`, `portal_wall_snapmirror_lag_*_hours`).

### Operations — VI & NetApp: rules behind the page (1.157.0)

#### Centers and counting

The first capture group of `portal_wall_site_pattern` identifies the center on each vCenter and NetApp cluster name.
For example, `^(SITE[A-Z])-` puts `SITEA-vc.corp.example.mil` and `SITEA-na` together.
An empty pattern uses the standard four-letter, two-digit prefix. Hosts, VMs and datastores inherit the vCenter code.
Storage inherits the cluster code. **No site** collects unmatched owners once. A single center skips the center level.

If an aggregate, volume and datastore on one verified path all raise alerts, they are one cause at the highest priority. Shared storage without a unique path keeps its own entry. Individual stale readings, failed reads and undated EMS alerts count as **Not read** and never as OK; they stay open for inspection.

An EMS event older than half the reported `ontap_ems_hours` window drops from P1 to P2 or from P2 to P3.
The cutoff is at most 24 hours and defaults to 24 hours if the window is unavailable. The EMS panel retains the source severity.

**Capacity bars** use the warning and critical percentages for used space. A volume can have a green bar and a red status.
Read the reason chip or alert for the cause, such as **Offline**, **Snapshot overflow** or **Runway 2 d**.
With zero snapshot reserve, snapshot data already counts toward used space and raises no separate alert.
Live runway requires at least 24 hours of samples at the current size and uses `ontap_live_days_warn` and `ontap_live_days_crit`.
A full volume needs no trend to show critical.

**NetApp** groups SnapMirror by source → destination. Either endpoint matches the filter. Alerts belong to the destination.

The legacy **ANCC** top-bar dropdown and wall views (Ops board / service lights, Cockpit, Capacity, wall VMware/ESXi view, and Network/AD wall views) are retired and replaced by one unified **Operations** dropdown menu containing **VI & NetApp | Active Directory | Site map**. No user-visible portal pages or menus display `"ANCC"`.

- **URL consolidation & redirects (302, never 404):**
  - `/portal/ops` is the canonical **VI & NetApp** workspace (`static/vi-netapp.js`, `static/vi-netapp.css`, `/portal/api/ops`).
  - `/portal/wall` (including all `?view=...` and `?area=...` parameters), `/portal/ancc`, `/portal/ancc-ops`, and `/portal/vi-netapp` redirect (`302`) to `/portal/ops` (with `#vmware` for `?view=vmware` and `#netapp` for `?view=storage` or `?view=capacity`).
  - `/portal/esxi` redirects (`302`) to `/portal/ops#vmware` (forwarding `?ds=` as `?q=`).
  - `/portal/netapp` redirects (`302`) to `/portal/ops#netapp` (preserving `?site=`).
- **What each tab reads:**
  - **VMware:** Clusters with vSphere **HA state**, expandable **ESXi Hosts → Datastores → VMs** hierarchy with live-only ONTAP **"Backed by"** matching (VMFS by LUN serial for both shared and single-host datastores; NFS by export path + data LIF IP; unmatched datastores show **`Not verified`** — no cached DB name fallback), **Datastores Days-to-Full** forecast bars (85%/95% limits), each host's build with **Same as most** or **Differs from most** (the majority build in the ESXi Hosts header), active **Host Alarms** (planned maintenance suppressed), and **Orphaned & Inaccessible VMs** (templates and vCLS VMs excluded from both inventory and workload counts).
  - **NetApp:** **Aggregates** capacity & days-to-full bars (85% warn / 97% hard limit; unread usage stays `NULL` in the report DB and grey **`Unknown`** in the UI, never `0%` green), **Volumes & LUNs** listing **all** verified datastores per volume, worst LUN state + **`N LUNs`** (an offline LUN marks the volume critical), days-to-full, **Snapshot Reserve Overflow** (from live `space.snapshot.*`), **SnapMirror** lag & health, **HA Readiness & Failed Disks / Spares**, **EMS** worst KNOWN severity with collection errors shown separately (`1 cluster not read` / `N clusters not read`, never lowering known severity), **ONTAP Version Drift vs Majority**, and **Top-10 Volume Latency & IOPS** (when `ontap_live_perf` data exists).
- **Expand** opens the form in Check mode with the volume, LUN or datastore selected. On an aggregate, pick a volume or LUN. On a volume with several LUNs, pick a listed LUN or open it from its row. If you have permission to expand but no exact target is available, **Expand not offered** explains why.
- **Unmanage warnings.** `portal_ops_unmanage_flag_hours` defaults to `8` hours and accepts values from `1` to `720`.
- **Feedback:** **Useful / Wrong / Noisy** on a problem (on **VI & NetApp**) or on the page itself (via the **Feedback** button in the head of every Operations page: **VI & NetApp**, **SnapMirror**, **NetApp snapshots**, **Containers**, **Ticket insights**, **Active Directory**, and **Site map**; stored as item type `page` with that page's key and name) is saved in `PORTAL_DATA/ops-feedback.jsonl` (`0600`) with an optional note up to 500 characters.
  - Controlled by `portal_wall_feedback` (off hides the button on every page and refuses posts). Sending page feedback requires permission to open that page; sending item feedback on **VI & NetApp** requires permission to open **VI & NetApp**.
  - Visible only to portal admins at `/portal/ops/feedback` (and `/portal/ops/feedback.csv`); filter by **Page** in the **Item** menu.

#### Alert rules (1.157.0)

The alert list on **Operations → VI & NetApp** (`#overview`) has no alert state of its own. **Acknowledge** and **Hide** work through the shared hide list (see *Needs attention actions*, 1.204.0); there is no snooze. An old `/data/ops-alert-state.json` is never read.

- **One alert identity:** Every alert has a collision-free key (`source|sha256(full_id)|condition`; VM keys include the VM moref; LUN keys the full LUN path `volume/qtree/lun`, also for report-DB LUN readings; datastore keys the datacenter, and the expanded host row looks its datastores up by `(vCenter, datacenter, name)`).
- **One list:** every critical or warning NetApp row (aggregate, volume including its LUN readings from the live feed or the report DB, node) is one `P1`/`P2` alert, and a volume's snapshot finding is its own alert beside it (`vol_snapshot`, 1.204.0); Overview counts confirmed chains from that list.
- **Browser refresh:** a response is applied only if every alert validates and the page renders without error. Anything else (HTTP error, empty `200`, invalid or partial data, a render error) keeps the old board **and the selected site**, shows **`Refresh failed HH:MM - showing data from HH:MM`** (never `All good`).
- **Failed ONTAP poll:** during a NetApp read outage the board shows the last live values, marked stale with their read time and age (the last 99% reading and the unreachable alert appear under **Not read**); the report database fills in only objects the live read never saw.
- **Expected alarms:** vCenter and host alarms whose name (as read from vCenter; a name that could not be read never matches) matches `portal_ops_alarm_info` (same patterns as `vm_health_alarm_info`, default `When ESXi Certificate Mode is set to custom*`) show as info **`expected`**: never `P1`/`P2`, never a host hardware light, never a tile colour.

### VMware hosts and aggregate dependencies (1.161.0)

The VMware tab starts with vCenters, clusters and ESXi hosts. **Cert days** comes live from each host's certificate manager and turns amber at `cert_warn_days` and red at `cert_crit_days`. If the vCenter read account may not read host certificates, Cert days says *Not read*, the rest of the page keeps reading, and the portal asks again an hour later. N+1 checks whether the active hosts can lose one host and stay below both critical load limits.
Open an aggregate from a VMware datastore chip, a NetApp aggregate row or the Overview **Fullest aggregate** gauge. The drawer lists its volumes, verified datastores and VMs ranked by committed disk space on each datastore.
Use **Copy list** for the full dependency list or **NetApp - expand** to open the existing expansion template. The drawer survives refresh and its `#aggr=` link reopens it.
Press **Esc**, select **Close**, or click outside the drawer to return.

### Operations — groups on VI & NetApp (1.159.0)

Turn it on with **More → Group by**. Hosts and datastores on the VMware tab fold into **group bands**. The header shows the group's worst state (critical > warning > not read > ok; planned maintenance stays grey and never raises a group), its counts and where it came from. A folded group that turns critical goes red with a pulsing **NEW critical** (no motion with reduced motion).

- **Automatic groups (1.177.0, no settings):** *Center* is the normal view: one section per center, by the owning vCenter’s site code. *Cluster* shows one band per vSphere cluster; a datastore goes in the cluster of the hosts that mount it, or *Other* when they are in several. *Name* groups names that are the same without the domain and the number at the end (`esx-prod01`, `esx-prod02` -> `esx-prod`); a name with no partner goes in *Other*. `portal_ops_group_default` (cluster | name | words | all | none) sets what a viewer starts with; a viewer's own choice is remembered in their browser.
- **Groups from the settings:** `portal_ops_groups` - `{Testing: [test, tst], Backup: [bkp, backup]}` (or a list of `{name, words}`). Names are split at `-`, `_`, `.` and spaces, any case; a word with digits at the end also counts without them (`bkp01` -> `bkp`). The first rule that matches wins; the others show as an "also X" tag. A bad value is a warning on the page, never a crash.
- **Groups made on the page:** **Select to group** -> tick hosts or datastores -> *Add to group* or *New group*. They are **shared on the portal** (`ops-groups.json` in the data volume): everyone sees the same groups; only portal admins change them; each change is one line in **Activity** ("Groups changed"). A page group wins over a word rule. Everything else is **Not grouped**.
- **Bar:** *Group by* Center / Cluster / Name / Word rules / Words + own; *Order* Worst first / Settings order; *Edit groups...* (the numbered rules with what each matches now, **Try a name**, the groups made here with rename / delete); *Hide bar*. Folds and the bar's choices are remembered per browser.
- **Reusable:** `OpsKit.groupItems`, `OpsKit.groupHeader`, `OpsKit.groupRotator`, `OpsKit.groupTry` in `static/ops-kit.js` (the kit's header says how); `ops_groups.py` holds the rules and the store.

### Operations — SnapMirror (1.157.0)

`/portal/ops/snapmirror` (menu **Operations → SnapMirror**; JSON at `/portal/api/ops/snapmirror`) lists **every SnapMirror relationship** the portal knows, like ONTAP's "Volume Relationships" view, for information only: no Expand, no Run, no template link - the volume names link to the VI & NetApp page's NetApp tab (a search).

- **Live view.** The rows are the portal's live ONTAP reads (the wall collector's `NetApp ONTAP` credential, `wall_live.py` - the same reads the VI & NetApp dashboard uses): `/api/snapmirror/relationships` on each configured cluster (the destination side; ONTAP 9.11+ also gives the schedule, total transferred bytes and times) plus, **best effort and isolated**, the source side (`list_destinations_only=true`, so a relationship whose destination cluster is not configured is still listed, marked **source only**) and `/api/cluster/schedules` (the lag check). A failure of those two (HTTP 400/404/5xx, a timeout, an older ONTAP) never discards the destination read; the page says "source side not read on X" / "schedules not read on X". A 401/403 on any part is that cluster's read failing (auth), never published as ok. A cluster whose poll failed keeps showing its **retained last snapshot**: every row marked "stale · read HH:MM (age)", judged by the same rule - never dropped, never replaced. A cluster never read is "not read (last live read HH:MM or never)", counted in the Relationships tile, never shown as healthy.
- **Saved runs (1.159.5).** The time bar shows the last 14 calendar days in the portal time zone. Choose a day and run to see its relationships, counts, map and legend as of the refresh job's read time. The banner identifies the run, and the URL keeps its ID for sharing. Auto-refresh resumes when you choose **Now** or **Back to now**. Saved relationships use the lag measured at collection and the same portal warning and critical limits as live relationships. The day squares use the refresh job’s saved worst state. Runs from before summaries were recorded remain selectable and contribute an unknown state. The history banner reports incomplete source or destination reads and any storage cut. If a live refresh fails, the pill shows STALE with the age of the last successful read, or NOT READ if none succeeded. The read-only endpoints below `/portal/api/ops/snapmirror` are `days`, `runs?day=YYYY-MM-DD` and `run?at=<run_id>`.
- **Dedupe:** a relationship is its source path + destination path (normalized to `svm:volume`, any case) + destination cluster, so one relationship written both ways (`A://svm/vol` on the source, `svm:vol` on the destination) is one row while two destinations of one source stay two; when two reports disagree the **worst** state wins and the row says "reported by both A and B (the other says …)". The **LIVE / STALE / NOT READ** pill shows the newest read and the 45 s countdown; **Sources … details** under the table lists every read with its age and notes (a cluster not reached, a list ONTAP did not give whole = "list incomplete", the 20000-row safety cut).
- **One health rule** (`snapmirror_page.judge`; the same text in `plugins/filter/ontap_live_filters.sm_judge` for the report rows, and the dashboard's live rows call it): broken off, `healthy: false` or lag ≥ the critical limit = **critical**; lag ≥ the warning limit or over twice the schedule period, paused, quiesced, uninitialized, out of sync = **warning**; health and lag both not read = **Unknown** (grey, never green - a running transfer alone stays grey "Transferring"); a running transfer = **Transferring**; else **Healthy**. The limits are `portal_wall_snapmirror_lag_warn_hours` / `portal_wall_snapmirror_lag_crit_hours` (default 24 h / 72 h), named on the page and drawn as marks on each lag bar.
- **The page:** six tiles (click to filter; replicated capacity sums the rows with a byte value - ONTAP's total transferred bytes, else the last transfer sizes - and says "≥ … · N without size" when some have none, "?" when none has), a filter by system or site that matches the **source or the destination**, type (Mirror, Vault, Mirror-vault, Synchronous, SVM-DR, Consistency group, Load-sharing), mirror state, seen side, search, sortable headers, a **Columns** menu (remembered in the browser), the collapsible map strip (**Hide map** folds it to one summary line - clusters, sites, lines, failed -, remembered per browser; one node per cluster inside its site's box, with forward and return routes on opposite sides, source → destination lines with count and worst state, moving dashes while a transfer runs - the **Motion** button or the system's reduced-motion setting turns them off -, hover a row to light its line and a line to list its relationships, click a line to pin that list, click a cluster to filter), and the reason under its row. No side scroll at 1280 or 800 px: under 900 px the Type, Transfer time and Policy columns are hidden, not squeezed (the Columns menu brings one back). Long names never break mid-word: they truncate with "…" and carry the full text as a tooltip.
- **Files:** `snapmirror_page.py` (the JSON builder and the page body), `static/snapmirror.js` (fetch, tile and column config, map mapping), `static/snapmirror.css`, on the shared **ops-kit** (`static/ops-kit.js`, `static/ops-kit.css`: tiles, live pill, config-driven table with the no-bad-wrap rules, flow map strip, collapsible card, chips - its header says how to build the next page with it). Tests: `tests/test_snapmirror_page.py` (filter rows for the CLI and REST shapes, the schedule lag check, fields not read, the source side merge, the one judge equal in all three places, the isolated source-side read against an in-memory ONTAP answering 400 or timing out, a 401 there failing the cluster, the retained snapshot after a poll error, the dedupe, the capacity sum, the incomplete-list flag end to end, the routes, and the real page in headless Chrome at 1280 and 800 in light and dark: rows, tiles, lines, hover, the fold, no side scroll, no wrapped numbers or broken names, no action buttons).

### Coded ANCC & Operations errors

### SA-ANCC-01
**Cause:** An ANCC view feature is disabled (e.g., `portal_wall_monitor`, `portal_wall_health`, or `portal_site_map` is `false`) or the wall collector is waiting.  
**Fix:** Enable the view setting in `playbooks/group_vars/all.yml`, attach the required credential, and re-run **Site portal - deploy**.

### SA-ANCC-02
**Cause:** The SolarWinds address or login is missing.
**Fix:** Attach the **SolarWinds (read-only)** credential to **Site portal - deploy** and redeploy.

### SA-ANCC-03
**Cause:** Invalid `portal_wall_service_from` or `portal_wall_site_from` rule syntax (must be `group:<glob>` or `property:<name>`).  
**Fix:** Correct `portal_wall_service_from` / `portal_wall_site_from` in `playbooks/group_vars/all.yml` and re-run **Site portal - deploy**. See `docs/SITE_PORTAL.md#sa-ancc-03`.

### SA-ANCC-04
**Cause:** Invalid value in `portal_wall_service_priority` (each tier must be `1`, `2`, or `3`).  
**Fix:** Set every `portal_wall_service_priority` value to `1`, `2`, or `3` in `playbooks/group_vars/all.yml` and re-run **Site portal - deploy**. See `docs/SITE_PORTAL.md#sa-ancc-04`.

### Operations — VM performance history on VI & NetApp (1.207.0)

The **VMware** tab reads stored VM performance history live from the report database (`vm_metric_day`) using the same **View** right as **VI & NetApp** (no new right).

- **No cache and no auto-refresh:** Each request reads `vm_metric_day` directly with no process cache, no single-flight lock, and no ETag/304 polling. The page loads history when the view opens, when the window or center changes, and when you click **Refresh**. A visible line states `History updates once a night` with the newest day shown.
- **Summary line and list:** On **Hosts and datastores**, one line reads `From history (7 d): n busy CPU · n waiting for CPU · n memory high · n taken back · n at CPU limit · n gaps`. Clicking any count opens the **VMs from history** list filtered to that lens, with a search box, window chips (`7 d` / `30 d`), **Refresh**, sortable day-count columns (`Days over` counts distinct days where any limit was met), site groups with `show all n`, and a link to the **Right-sizing** tab. Every list request reads ONLY the daily table (`vm_metric_day`) with a fixed number of SQL statements per vCenter regardless of VM count (zero per-VM loops, zero blob reads). Site and center filters are applied to configured vCenters before any query, and two configured vCenters sharing an instance UUID are refused (`SA-OPS-07`).
- **VM sheet tabs:** Clicking a VM opens its sheet, labeled `Daily values.`, with two keyboard-accessible tabs (`ArrowLeft`/`ArrowRight`/`Home`/`End`):
  - **Overview:** coverage (`N of M days` derived from the displayed range), quick-jump buttons to **Over time**, the stored result from the **Right-sizing** tab (read through the same `RightsizeReader` and `vm_rightsize_result` table, offering the `#rightsize/vm/<id>` link only when the Right-sizing reader can show that VM, or the plain line `No right-sizing result yet`), and a folded, read-only **Daily numbers** table showing stored daily `p50`, `p95`, `p99`, and busiest values as stored (percent of that day's configuration). The portal never computes a sizing verdict or window p95 summary.
  - **Over time:** stored daily series only (`7 d` / `30 d` / `100 d`): `p50–p95` band and busiest dots for CPU, memory, and CPU ready; daily busiest (`max`) bars for taken-back memory (ballooned / swapped); gap hatching without bridging missing days; event markers (including resizes); and dashed limit lines with labels outside the plot area in the right margin. Stored daily values appear in the hover readout and the **Daily numbers** table.
- **API and strict input checks:** `GET /api/ops/vm-history` (daily table only, `days=7` or `30`, fixed queries per vCenter) and `GET /api/ops/vm-history/vm` (stored daily rows only for `7d`/`30d`/`100d`, zero schema metadata queries). One strict parser validates query length, parameter names, duplicate keys (rejected), 1–4 digit bounds before `int()`, and allowed values; anything else returns HTTP `400` (`SA-OPS-08`). Opening `#rightsize/vm/<id>` for a VM not in the loaded Right-sizing list fetches that single stored row via `GET /api/ops/rightsize?id=<id>`. Empty states cover missing database config, unreachable database or duplicate vCenter UUID (`SA-OPS-07`), and VMs with no history yet. Historical-only VMs absent from live inventory show power state and priority as `not known - not in the inventory now`.

### SA-OPS-01
**Cause:** No `VMware vCenter` credential is configured or the vCenter live collector feed is missing/stale.  
**Fix:** Attach the **VMware vCenter** credential to **Site portal - deploy**, check vCenter connectivity and TLS trust, and wait for the next poll.

### SA-OPS-02
**Cause:** No `NetApp ONTAP` credential or `portal_wall_ontap_clusters` is configured, or the live ONTAP poll failed.  
**Fix:** Configure `portal_wall_ontap_clusters`, attach the **NetApp ONTAP** credential to **Site portal - deploy**, and check ONTAP API reachability.

### SA-OPS-03
**Cause:** The Operations VI & NetApp model module (`ops_model.py`) is missing from the portal container files.  
**Fix:** Re-run **Site portal - deploy** so `ops_model.py`, `static/vi-netapp.js`, and `static/vi-netapp.css` are copied into `portal_config_dir/app`.

### SA-OPS-05
**Cause:** The SnapMirror page module (`snapmirror_page.py`) is missing from the portal container files, or the page could not read `/portal/api/ops/snapmirror` (the portal did not answer, or the login is not a reader).  
**Fix:** Re-run **Site portal - deploy** so `snapmirror_page.py`, `static/ops-kit.js`, `static/ops-kit.css`, `static/snapmirror.js` and `static/snapmirror.css` are copied into `portal_config_dir/app`; open the page with the card and check the portal's log.

### SA-OPS-06
**Cause:** `/data/ops-pins.json` on the portal data volume is damaged, unreadable, too large, not a regular file, or has an unsupported format. The portal keeps the page open, shows this code in the **Pinned** column, refuses all pin changes, and never overwrites the file.  
**Fix:** Inspect and fix or restore `/data/ops-pins.json` from backup (or remove it to start with an empty list), then reload **VI & NetApp**.

### SA-OPS-07
**Cause:** The portal could not read VM performance history from the report database (`vm_metric_day` or `schema_version`), the database login was refused, the schema version is unsupported, two configured vCenters share the same instance UUID, or the helper module is missing.  
**Fix:** Verify the **Report database** credential (`report_reader` SELECT on `vm_metric_day` and `schema_version`), confirm the database container is reachable from the portal host, run **VM - collect performance** if the table is missing, ensure every configured vCenter has a unique instance UUID, and redeploy **Site portal - deploy** if modules are missing.

### SA-OPS-08
**Cause:** A VM performance history request used a query string that was too long, had too many, duplicate, or unexpected parameters, non-ASCII or oversized (>4-digit) integers, control characters, or an out-of-range value (`days`, `site`/`center`, `id`, or `range`).  
**Fix:** Supply each parameter at most once using only supported values: `days` (`7` or `30`), `site`/`center` (1–32 alphanumeric/`-`/`_` characters), `id` (1–256 printable characters), and `range` (`7d`, `30d`, or `100d`).

### SA-HIDE-01
**Cause:** The account lacks effective Hide access. A block or expired grant can remove it.\
**Fix:** Check My access. Ask a portal admin to check View and Hide in Admin > Access.

### SA-HIDE-02
**Cause:** The object, group, reason or end date is invalid.\
**Fix:** Pick a listed object or group and a reason. Only Other takes a note of 1–60 characters. Choose today or later in Berlin, or no end date.

### SA-HIDE-03
**Cause:** An object or rule disappeared or changed identity.\
**Fix:** Refresh Hidden and ignored and check the full location before picking again.

### SA-HIDE-04
**Cause:** The list changed after the page read it.\
**Fix:** Review the latest entries and save again.

### SA-HIDE-05
**Cause:** The team has pinned the object.\
**Fix:** Choose Ignore or have someone with Pin unpin it first.

### SA-HIDE-06
**Cause:** The selection, request or saved list is too large.\
**Fix:** Save up to 100 objects or acknowledgements at once within 65,536 bytes, or use a rule. Remove obsolete entries if the list reaches its limits or 16 MiB.

### SA-HIDE-07
**Cause:** The portal could not read or validate `/data/ops-hide.json`. All objects count and the portal refuses to overwrite the file.\
**Fix:** Check the file type, permissions, size and JSON. Repair it or restore a known good backup and reload the page.

### SA-HIDE-08
**Cause:** The portal could not save the shared list.\
**Fix:** Check free space and write permissions on the portal data volume. Refresh to see what was saved before retrying.

### SA-HIDE-09
**Cause:** Undo expired, was already used, belongs to another person or refers to an earlier revision.\
**Fix:** Open Hidden and ignored, review the current list and change the entry there.

### SA-HIDE-10
**Cause:** This finding must stay visible. A reading may be missing.\
**Fix:** Check the reason under **Always shown** and use **Acknowledge**.

### SA-HIDE-11
**Cause:** A selected copy is broken off and the end date is missing or too far away.\
**Fix:** Check the selection or rule preview. Choose today through 30 days from today in Berlin.

### SA-HIDE-12
**Cause:** An acknowledgement note has more than 60 characters or contains a line break or control character.\
**Fix:** Shorten the note to one line or leave it empty.

### SA-HIDE-13
**Cause:** The problem or acknowledgement is no longer on the shared list.\
**Fix:** Refresh **Needs attention** and select the current rows.

## Sources (VI & NetApp)

Portal admins and users with the **Sources** right on **VI & NetApp** (`Admin > Access`, `page_ops_sources`, requires **View**) can add, test, re-test, and remove vCenter and NetApp ONTAP sources from the **Sources** panel on **VI & NetApp**.

- **Switch:** `portal_sources: true` (`PORTAL_SOURCES=1|0`). When off, the panel lists sources read-only and `POST /api/ops/sources` returns `403`.
- **Allowed domains:** `portal_sources_domains` (`PORTAL_SOURCES_DOMAINS`, comma list). Each domain needs at least one dot. When empty, the deploy takes domains from the portal server and settings sources whose names have at least three labels. Host names only (no IPv4), port 443, verified TLS always.
- **Reach:** Portal-added sources are read live by the portal and appear on **VI & NetApp** and its VMware/NetApp tables. They are **not** included in e-mail reports or the report database (marked **Not in e-mail reports**).
- **Visibility:** `GET /api/ops/sources` returns credential IDs, credential names, usernames, and the AAP login pick list only to users with the **Sources** right.
- **Password handling:** A new login password is sent only as `extra_vars.src_new_password` to **Site portal - sources** after verifying its playbook and enabled password survey. The portal never stores or logs it.
  Keep pipelining on because with it off Ansible writes module arguments, including this login, to a private, short-lived temporary file on the portal host, as it does for every module that takes a secret.

### SA-SRC-01
**Cause:** Name not found from the portal server.  
**Fix:** Check the name or DNS.

### SA-SRC-02
**Cause:** No answer on port 443 in 10 s.  
**Fix:** Check the firewall.

### SA-SRC-03
**Cause:** Login refused.  
**Fix:** Check account and password; nothing was saved.

### SA-SRC-04
**Cause:** Not a vCenter 7.0+ / ONTAP cluster.  
**Fix:** Give the vCenter or cluster name.

### SA-SRC-05
**Cause:** Certificate not trusted.  
**Fix:** Add the CA to `portal_trust_host_cas`, run **Site portal - deploy**.

### SA-SRC-06
**Cause:** Already read as `<name>`.  
**Fix:** Nothing to add.

### SA-SRC-07
**Cause:** Live logins are stopped.  
**Fix:** Fix the named login, run **Site portal - deploy**.

### SA-SRC-08
**Cause:** AAP did not start **Site portal - sources** (or its playbook/password survey check failed).  
**Fix:** Run **AAP - set up job templates**, then **AAP - set up portal actions**.

### SA-SRC-09
**Cause:** The portal container gave no answer, AAP denied access to the job or could not find it, or the job was still unfinished after 20 minutes.

**Fix:** Run **Site portal - deploy**.

### SA-SRC-10
**Cause:** Credential type missing or wrong for this kind.  
**Fix:** See `aap/credential_types/README.md`.

### SA-SRC-11
**Cause:** The setup login may not create a credential or start job 2.  
**Fix:** Give it organization admin.

### SA-SRC-12
**Cause:** Test is old or does not match.  
**Fix:** Test again, then Add.

### SA-SRC-13
**Cause:** Name is outside the allowed domains (`<domains>`).  
**Fix:** Use a name in these domains, or add the domain to `portal_sources_domains` and run **Site portal - deploy**.

### SA-SRC-14
The portal cannot store this login because an input contains `{{`, `{%` or `{#`.
Create the credential in AAP and pick it from the list. Use a credential name without those markers so it appears in the list.

## Taking it out

1. Take the lines out of STIG Manager's nginx: delete the `/portal/` lines you added (step 5), then `nginx -t` and
   `nginx -s reload`. Do not put the old copy back: it may undo changes made since.
2. `sudo systemctl stop site-portal-app` (and `site-portal-nginx` with its own nginx).
3. Remove `/etc/containers/systemd/site-portal-*`, then `sudo systemctl daemon-reload`.
4. `sudo podman secret rm site-portal-aap-token`. Keep the volume `site-portal-data` (the log) as long as you need
   the record, then `sudo podman volume rm site-portal-data`.
5. With its own nginx: remove the container `site-portal-nginx` and its image (`sudo podman rm` and
   `sudo podman rmi`, by name), and the folder `/etc/site-portal/tls`.
6. Remove the podman network `site-portal` (`sudo podman network rm site-portal`).
7. Remove `/etc/site-portal`.
8. In AAP: remove the job template `Site portal - deploy`, the portal account's roles on workflows 40, 44, 45 and 49
   to 51, its token, then the account.
9. What step 102 made (see the *AAP - set up portal actions* job results and its
   `aap_setup_fingerprints` artifact): the workflows 40, 44, 45, 49, 50 and 51, their job templates (`workflows.yml` in
   `roles/site_portal_stack/files` lists them), *Workflow gate - has a plan*, and the schedules of
   `portal_setup_schedules`. Remove a workflow first, then its templates. The job never deletes them itself. Keep what
   you use elsewhere (workflow 40, the gate). Then the job templates `AAP - set up portal actions` and `AAP - add
   workflow gates`.
10. Set `report_portal_url: ""` again, and run the report jobs again: the buttons go.

## Not yet

- **Tried on a real AAP and STIG Manager?** Not yet. It was tested end to end on podman with a stand-in AAP API
  (`tests/site_portal/fake_aap.py`: launch, job events, workflow nodes, approvals), an nginx with client
  certificates standing in for STIG Manager's, and its own nginx - as a user (rootless podman, `portal_scope: user`),
  not as root. The AAP calls follow AAP 2.5's API (`api/controller/v2/`); their field names were not checked against
  a real AAP. Try it on a test server first, and run step 4 as Check.
- **AAP's live output** is read every few seconds, not streamed.
- **Revocation** of cards is nginx's: `ssl_crl` in STIG Manager's nginx, or `portal_crl_file` with its own. The
  portal does not ask OCSP.
