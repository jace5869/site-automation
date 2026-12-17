# Mail relay whitelist - one address per line; add or remove an IP address, with an approval

One job puts the list one address per line, each named ([Format the list](#format-the-list-one-address-per-line)).
Two AAP workflows change the list of addresses your mail relay accepts mail from - Postfix's `mynetworks` (a third
removes the ones that sent no mail in six months: [Remove the addresses that sent no mail](#remove-the-addresses-that-sent-no-mail)):

- **Mail relay - add an IP**: the IP address(es) and a **required comment** (the name and/or service they are for).
- **Mail relay - remove an IP**: the IP address(es).

The IP field takes one address, a subnet, or several separated by commas: `198.51.100.3`,
`198.51.100.0/24`, `198.51.100.3, 198.51.100.4, 203.0.113.0/28` (spaces, semicolons or one per line work too).

Both workflows use the same approval steps.

```workflow
[Mail relay - whitelist plan]
   |  Run on success
   v
[Workflow gate - has a plan]
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Mail relay - apply the approved whitelist change]
```

On gate failure, **Workflow end - nothing to approve** succeeds only if the plan reported
`mail_relay_outcome: nothing`. For any other result, open the failed gate job.

1. The **plan** checks the request, reads the list on every relay and emails the result. If changes are needed,
   the "waiting for approval" email shows the exact lines. It changes nothing.
2. The **gate** and **apply** require `mail_relay_outcome: changes` and a `mail_relay_plan` whose job ID
   matches `mail_relay_plan_job`. If every address is already listed for an add or absent for a
   removal, the plan emails **Nothing to change** and ends green without a plan. The gate shows red, then
   **Workflow end - nothing to approve** ends the workflow green. No approval or apply job runs.
   For a mixed request, only the changes go to approval. The email lists skipped addresses and any covering subnets.
3. A person **approves** or denies the plan.
4. The **apply** step writes exactly the lines the email showed, checks the configuration, reads the list back as
   Postfix does, reloads Postfix and emails the result.

By default the list is the `mynetworks` line of `/etc/postfix/main.cf`, kept as it is: an add puts `, 198.51.100.3`
at the end of the line (as a `lineinfile` with `'\1, {{ IP_address }}'` does) and one comment line per address
just above it, so the lines above `mynetworks` read as a table of who asked for what:

```
# 198.51.100.3       Payroll app (svc-payroll)  [added 2026-10-22 by jdoe]
# 203.0.113.0/28     Scanners, room 210  [added 2026-10-23 by asmith]
mynetworks = 127.0.0.0/8, 192.0.2.10, 198.51.100.3, 203.0.113.0/28
mynetworks_style = host
```

**Once the list is one address per line** ([the format job](#format-the-list-one-address-per-line)), an add puts
each address on a line of its own in its place in the order, its comment line just above it, and a removal takes
the address's line and the comment lines just above it:

```
mynetworks =
    127.0.0.0/8
    # Scanners, room 210  [added 2026-10-23 by asmith]
    203.0.113.0/28

    # Payroll app (svc-payroll)  [added 2026-10-22 by jdoe]
    198.51.100.3

    # web01.example.mil  Payroll [AAP]
    198.51.100.7
mynetworks_style = host
```

Only the `mynetworks` line (the last one in the file, as Postfix reads it, with its continuation lines) and these
comment lines are ever changed - `mynetworks_style`, `relayhost` and every other line stay byte for byte. A removal
takes the address out of the line, and its comment line when an add of this workflow wrote it; comments you wrote by
hand stay. Remove everything that was added and `main.cf` is the file it was before.

After writing, the apply step runs `postfix check` and `postconf -h mynetworks`: Postfix must read exactly the list
that was planned. If either fails, `main.cf` is put back from its backup and Postfix is not reloaded.

## Format the list: one address per line

The job **Mail relay - format the whitelist** (`playbooks/mail_relay_format.yml`) rewrites each relay's `mynetworks`
one address or subnet per line, the way the example above reads:

- **The order:** anything that is not an IPv4 address first (`[::1]/128`, a `cidr:` table, `$parameter`), as it was;
  then the subnets; then the single addresses - each in number order. A blank line between the single addresses
  (`mail_relay_format_blank_lines: false` for none). Postfix skips comment and blank lines inside a parameter.
- **A name for each single address** with no comment yet (subnets are not looked up):
  - its **name in DNS**, looked up **on the relay** - what `nslookup` would say from there (`getent hosts`: DNS and
    `/etc/hosts`, `mail_relay_format_dns_timeout` seconds each);
  - the **VM that has it** in vCenter - by its IP address (VMware Tools), else by that DNS name as the VM's name or
    guest host name - and the **folder the VM is in** (only that one, not the folders above it), which usually says
    the service: `/DC1/vm/Finance/Payroll` gives `Payroll`. Two VMs in different folders: no service (no guess).
    This needs the *VMware vCenter* credential on the template; without it the names are from DNS only, and the
    report says so.
  - Neither: no comment line, the address as it is.

  The comment line: `# NAME  SERVICE [AAP]` - the DNS name, two spaces, the service (the VM's folder), and `[AAP]`:
  this job wrote it. No name and no VM found (`-` in the report's *Each address looked up*): no comment line, the
  address as it is. Lines an older version wrote (`# NAME - SERVICE  [AAP mail relay format DATE job N]`) are still
  known as this job's: `mail_relay_format_refresh: true` looks those addresses up again and writes them the new way.
- **Comments kept:** a comment line an add wrote above `mynetworks` (`# 198.51.100.3   Payroll app ...  [added ...]`)
  goes onto its address, and that address is not looked up. A comment you wrote inside the list stays above its
  address (or at the top of the list). Comment lines above `mynetworks` you wrote by hand stay where they are.
- **The list keeps exactly its addresses**: only their order and the comment lines change. The job checks that
  before it writes, and after: `postfix check`, then `postconf -h mynetworks` must read the new list.
- **A copy first:** `main.cf.before-format-DATE-TIME`, next to `main.cf` on each relay (the report names it). A
  failed check or read-back puts that copy back. Postfix is not reloaded (the list is the same;
  `mail_relay_format_reload: true` to reload anyway).
- **Run it again** any time: a list that is one address per line already, with nothing new to name, is left as it
  is. `mail_relay_format_refresh: true` looks up again the addresses this job named before (yours stay).

**Do it:** a job template *Mail relay - format the whitelist*, playbook `playbooks/mail_relay_format.yml`,
credentials **Machine** and **VMware vCenter** (read-only is enough), Variables `mail_relay_group: <your group>`
and `report_email_to`. Launch it as **Check** first: nothing is written, and its report is printed and **emailed**
too, titled *dry run* (`mail_relay_format_check_email: false` to only print it). It shows:

- **vCenter:** how many VMs each vCenter gave, how many addresses matched a VM (by its IP address or its DNS name) and
  how many of those are in a folder - and, when that is none, why that usually is (the account sees no VM; or the
  addresses are not the VMs' own: NAT, a load balancer, servers that are not VMs).
- **Each address looked up:** every single address with no comment yet - its DNS name, the VM and its folder, or `-`
  where nothing was found.
- **The list on each relay,** as a Run would write it.

Then **Run**. To go back: copy `main.cf.before-format-...` over `main.cf`
(`postfix check`, `systemctl reload postfix`).

## Remove the addresses that sent no mail

A third workflow, **Mail relay - remove unused addresses**, finds the addresses on the list that sent no mail
through any relay in the last six months, and removes them after an approval:

```workflow
[Mail relay - unused addresses plan]
   |  Run on success
   v
[Workflow gate - has a plan]
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Mail relay - apply the approved whitelist change]
```

On gate failure, **Workflow end - nothing to approve** succeeds only if the plan reported
`mail_relay_outcome: nothing`. For any other result, open the failed gate job.

1. **The plan** (`playbooks/mail_relay_unused.yml`, read-only) reads on each relay its list and its **mail logs** -
   `/var/log/maillog` and every rotated copy next to it (`maillog-20260501`, `maillog.1`, gzipped or not), and an
   archive folder of old mail logs (`/var/log/maillog_archive`, and any folder the patterns name: every file in it and
   its folders with "mail" in its path, gzip, bzip2 or xz too; `mail_relay_unused_logs`), or the journal when there is
   no log file. The email's *How far back the logs go* table says how many files were read on each relay. A log line
   without a year gets it from its file's name (`maillog-20260101.gz`), else from when the file last changed. Months of
   logs on a busy relay can be gigabytes: reading them takes minutes per relay (line by line, little memory). A `.zip`
   archive is not read - unzip it into the folder. An address **sent mail** when a relay
   accepted a message from it: Postfix's `smtpd[...]: 4AbCd1: client=name[198.51.100.7]` line. A connection without a
   message (`connect from ...` only - a monitor, a scanner, a load balancer's health check) does **not** count; the
   table shows those connections apart. All relays' logs are read together: an address that sends through one relay
   only is in use on all.
2. **How far back the logs go**, per relay: the oldest line read. When a relay's logs do not reach back the six
   months asked (`mail_relay_unused_days`, 183), nothing is proposed - a quiet address could not be told from an
   unused one - and the email says how far back each relay's logs go. (RHEL's default keeps about 5 weeks of
   `/var/log/maillog`: keep them longer in `/etc/logrotate.d/syslog`, or set `mail_relay_unused_accept_short_logs:
   true` to go by what they cover.)
3. **The removal** of the single addresses that sent nothing goes on as a plan of the remove workflow: the email
   *Mail relay whitelist - waiting for approval: unused - remove ...* has the exact lines to be removed, each
   address with its last mail, and the table of every address on the list. Never proposed: `127.0.0.0/8`, anything
   that is not an address, `mail_relay_unused_keep`, and **subnets** - a subnet that sent nothing is listed, to
   remove with *Mail relay - remove an IP* if it is no longer needed. At most 50 at once (`mail_relay_unused_max`;
   the next run takes the rest).
4. **Approve** it, and the apply step removes exactly those lines (with their comment lines), as for *Mail relay -
   remove an IP*: the file backed up, `postfix check`, the read-back, the reload, the result emailed.
5. Then run **Mail relay - format the whitelist** to put the list in order and name what has no name yet.

When there is nothing to remove, the workflow ends green without approval. An unreadable relay fails the plan.
Short logs also fail the plan unless you explicitly accept them.

The email's tables:

| Table | What |
|---|---|
| How far back the logs go | each relay: its oldest and newest log line, how many days back, whether that covers the days asked, how many log files (or the journal) were read, any file it could not read |
| Each address on the list | address, address or subnet, on which relays, its **last mail** (the newest message any relay accepted from it, or from an address inside the subnet - `never in the logs`), how many messages the logs hold, how often it connected, and the verdict: *in use*, **UNUSED**, *Low: UNUSED subnet - listed only* (1.56.0: Low, worth knowing - nothing happens to it), *kept* |

**Set it up:** a job template **Mail relay - unused addresses plan**, playbook `playbooks/mail_relay_unused.yml`,
credential **Machine** (sudo on the relays: the logs are root's), Variables `mail_relay_group: <your group>`. Then the
workflow **Mail relay - remove unused addresses**: Variables `report_email_to: [mail-team@yoursite.mil]` (and
`mail_relay_group`); steps *Mail relay - unused addresses plan* -> **Run on success** -> *Workflow gate - has a plan* -> **Run on success** -> *Approval* (`Remove these
unused addresses from the mail relay whitelist?`) -> **Run on success** -> *Mail relay - apply the approved
whitelist change*. No survey. Try the plan template alone with Job type **Check** first: it reads the logs and prints
the same report (`DRY RUN: would email`) - the plan itself changes nothing either way.

| Setting | Default | |
|---|---|---|
| `mail_relay_unused_days` | `183` | days without mail that make an address unused (six months) |
| `mail_relay_unused_logs` | `["/var/log/maillog*"]` | the log files on each relay (patterns; a folder - `/var/log/maillog_archive` - its mail log files, its folders too - an archive elsewhere: add its folder, e.g. `["/var/log/maillog*", "/data/mail-archive"]`; a relay's own `host_vars` may differ) |
| `mail_relay_unused_journal` | `auto` | `auto`: the journal when no log file is there; `true`: as well; `false`: never |
| `mail_relay_unused_keep` | `[]` | addresses or subnets never proposed, e.g. a backup server that mails twice a year |
| `mail_relay_unused_max` | `50` | the most addresses one plan removes |
| `mail_relay_unused_accept_short_logs` | `false` | `true` = propose even when a relay's logs do not reach back the days asked |

## What it refuses

- An address that is not IPv4 (`198.51.100`, `198.51.100.300`, `abc`, `0.0.0.0`). A subnet wider than `/24`
  (`mail_relay_min_prefix`): a relay open to a wide range is an open relay. A subnet not written from its first
  address (`198.51.100.5/24` - the message gives `198.51.100.0/24`). One bad address refuses the whole request and
  names it. More than 20 at once (`mail_relay_max_ips`).
- An add without a comment, or a comment with characters other than letters, digits, spaces and
  `. _ , : ; ( ) / @ & ' + -` (no `#`, no `[ ]`, no line breaks: the comment goes into `main.cf`).
- A removal that would leave `mynetworks` empty.
- A relay that cannot be read (unreachable, the file is missing, no `mynetworks =` line): nothing waits for approval.
- The apply job on its own: it changes only what an approved plan says.

The approval email's *Note* also says when an address already relays through a subnet on the list (`198.51.100.9
can relay already: it is inside 198.51.100.0/24`), when a removed address **still** can (`... can STILL relay after
this: it is inside 198.51.100.0/24`), and which listed addresses sit inside a subnet being added or removed.

## Set it up (once)

1. **Inventory:** put the mail relay server(s) in a group named `mail_relays`, or put `mail_relay_group: mail`
   (your group's name, or host names: `"relay01.corp.example.mil,relay02.corp.example.mil"`) once in the inventory's
   Variables or `group_vars/all.yml` (1.165.0; a template's or workflow's own Variables still win). Every relay in the group is
   changed (a template's Limit narrows it - with `localhost` in it, e.g. `relay1,localhost`; a Limit without
   `localhost` is refused). The job templates need the **Machine** credential of an account that may use sudo on
   the relays.
2. **Where the list is** - the defaults are the `mynetworks` line of `/etc/postfix/main.cf`; nothing to set for that:

   | Setting | Default | Change it when |
   |---|---|---|
   | `mail_relay_style` | `main_cf` | `file`: the list is a file with one address per line (below) |
   | `mail_relay_file` | `/etc/postfix/main.cf` | main.cf is elsewhere (`host_vars` for a relay whose file differs) |
   | `mail_relay_parameter` | `mynetworks` | the list is another parameter |
   | `mail_relay_postconf` | `postconf` | `""`: do not read the list back after a change |
   | `mail_relay_check_command` | `postfix check` | another check; `""` = none |
   | `mail_relay_reload_service` | `postfix` | the service to reload; `""` = none (a reload is enough for `mynetworks`) |
   | `mail_relay_allow_subnets` / `mail_relay_min_prefix` | `true` / `24` | single addresses only / a wider subnet |

   A list **file** instead (`mynetworks = 127.0.0.0/8, /etc/postfix/mynetworks`): `mail_relay_style: file`,
   `mail_relay_file: /etc/postfix/mynetworks`; each address on its own line, its comment on the line above. A
   Postfix access map: also `mail_relay_entry_suffix: " OK"` and `mail_relay_postmap: true` (a `hash:`/`lmdb:` map
   cannot hold a subnet - the plan refuses one; use a `cidr:` table, `mail_relay_postmap: false`).

   A map line that refuses its address (`REJECT`, `DISCARD`, `554 ...`) is never changed by the jobs (1.41.0). That
   address is not on the list: a remove leaves the line, and an add says to change the line by hand.

   Put them in `playbooks/group_vars/all.yml`.
3. **Email:** the `report_email_*` settings in `all.yml` (your other report jobs use them already). Who gets both
   emails: `report_email_to`, set on each workflow. These reports are emailed only, not put on the report website
   (`mail_relay_web: true` to publish them there too; this needs `report_web_dest` in `all.yml`, as the website
   setup says - typed in a template's Variables it beats everything).
4. **Three job templates** (Automation Execution > Templates > Create template > Create job template):

   | Name | Playbook | Credentials | Notes |
   |---|---|---|---|
   | Mail relay - whitelist plan | `playbooks/mail_relay_plan.yml` | Machine | |
   | Mail relay - apply the approved whitelist change | `playbooks/mail_relay_approved.yml` | Machine | do **not** tick *Prompt on launch* for Variables |
   | Workflow gate - has a plan | `playbooks/workflow_gate.yml` | None | Prompt on launch for Variables |
   | Workflow end - nothing to approve | `playbooks/workflow_end.yml` | None | No prompts |
   | Mail relay - format the whitelist | `playbooks/mail_relay_format.yml` | Machine, VMware vCenter | [above](#format-the-list-one-address-per-line); no workflow |

   Both workflows use the first two templates. Leave *Concurrent jobs* off on the apply template (the
   default): the apply step reads the whole file, changes it and writes it back, so an add and a remove
   approved at the same moment then run one after the other instead of overwriting each other.

5. **AAP - set up job templates makes both workflows and the third below (1.107.0)**, each with its Variables
   (`mail_relay_action`) and its survey. Put `report_email_to` (and `mail_relay_group`) in the Variables of the job
   templates instead (*Mail relay - whitelist plan*, *Mail relay - unused addresses plan* and *Mail relay - apply the
   approved whitelist change*): the job never changes a template's Variables, and a workflow you change is listed as
   changed by hand. Update all three workflows together with the new end template before using the green plans.
   If the report says **needs update: run with aap_templates_overwrite**, review the differences and rerun
   setup with `aap_templates_only` limited to the affected workflows and `aap_templates_overwrite: true`.
   This replaces manual edits. An old workflow can still ask for approval with nothing to change.
   Apply refuses with **no current plan**.
   For manual setup, give each gate node `workflow_gate_var: mail_relay_plan` and `workflow_gate_no_change: true`.
   Link the gate on failure to *Workflow end - nothing to approve*. Leave plan failure unlinked.

   By hand: **Two workflows** (Create template > Create workflow job template), see
   [WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#38-add-or-remove-an-smtp-relay-whitelist-address-with-an-approval)
   for the editor:

   - **Mail relay - add an IP.** Variables:
     ```yaml
     mail_relay_action: add
     report_email_to: [mail-team@yoursite.mil]
     ```
     Steps: *Mail relay - whitelist plan* -> **Run on success** -> *Workflow gate - has a plan* -> **Run on success** -> *Approval* (name `Add this address to the mail
     relay whitelist?`, Timeout e.g. 24 hours) -> **Run on success** -> *Mail relay - apply the approved whitelist
     change*. Survey:

     | Question | Variable | Type | Required |
     |---|---|---|---|
     | IP address(es) - one, a subnet, or several separated by commas | `mail_relay_ip` | Textarea, max 400 | yes |
     | Name and/or service they are for | `mail_relay_comment` | Text, min 3, max 200 | yes |
     | Requested by (optional) | `mail_relay_requested_by` | Text | no |

   - **Mail relay - remove an IP.** The same, with `mail_relay_action: remove`, the approval named `Remove this
     address from the mail relay whitelist?`, and only the IP question in the survey.

   The survey variable may be named `IP_address` instead of `mail_relay_ip` (the name your older playbook used) if
   Orchestrator already sends that.

   **Who may approve:** the workflow > User Access > Add roles > **Approve**. The email says where: Automation
   Execution > Administration > Workflow Approvals. `mail_relay_approve_url` puts a link in the email (copy that
   page's address from your browser).

## Starting it from Orchestrator (or any other tool)

Launch the **workflow**, not a job template: a job template has no approval. With a survey, AAP takes only the
survey's variables from a launch, so send exactly these names:

```
POST https://<aap>/api/controller/v2/workflow_job_templates/<id>/launch/
{"extra_vars": {"mail_relay_ip": "198.51.100.3, 198.51.100.4", "mail_relay_comment": "Payroll app (svc-payroll)",
                "mail_relay_requested_by": "jdoe"}}
```

Without `mail_relay_requested_by` the comment names the AAP user that launched it (Orchestrator's account).
A value with a trailing line break is fine (it is trimmed). The launch answers with the workflow job's id: its
status is `successful` once applied or when nothing needs changing, `failed` when the plan refused or the change failed, and the approval shows
in the workflow job while it waits.

## Try it without changing anything

Launch the add workflow with an address that is already on the list: the plan emails *Nothing to change* and
the workflow finishes green. Try removing an absent address for the same result. Or set the apply step's *Job type* to **Check** (and *Show changes* on): after the approval it shows the
lines it would write and changes nothing.

## When something goes wrong

| You see | It means | Do |
|---|---|---|
| `mail_relay_action is '': set it to add or remove` | the workflow's Variables lack it | add `mail_relay_action: add` (or `remove`) to the workflow's Variables |
| `No relay server to change: the inventory has no host in 'mail_relays'` | no such group in the inventory | name the group, or put `mail_relay_group: <your group>` in both workflows' Variables |
| `mail_relay_ip '...': ...` | an address is not usable; the message names it and says why | launch it again with IPv4 addresses or subnets, separated by commas |
| `mail_relay_comment is required: ...` | empty, too short, or a character that is not allowed | the name and/or service, letters and digits |
| `Nothing to change: ... already on the whitelist` or `... not on the whitelist` | the requested state already holds | nothing to do |
| `... is not on <relay>: set mail_relay_file` / `no 'mynetworks =' line in it` | the list is elsewhere | `mail_relay_file` (or `mail_relay_style: file`) in `all.yml` or the relay's `host_vars` |
| `would leave mynetworks empty` | a removal of every address on the list | keep at least one (`127.0.0.0/8`) |
| `Nothing to change: no approved plan (mail_relay_plan) reached this job` | the apply template was launched by itself | launch the workflow |
| `The new list did not pass: ... is back as it was` | `postmap`, `postfix check` or the read-back (`Postfix reads mynetworks as ...`) failed after the change | the file was put back byte for byte and nothing was reloaded; read the message, launch again |
| `The list would not keep exactly its words` (format) | the new list would not hold the same addresses - a bug | nothing was written; send the job's output |
| *No VMware vCenter credential on the template* (format) | the names are from DNS only | attach the *VMware vCenter* credential and run it again with `mail_relay_format_refresh: true` |
| `... already on the list now (changed since the plan)` | someone changed the list between the plan and the approval | nothing to do; the email says which relay and address |

Tests: `bash tests/mail_relay/run_mail_relay_test.sh` (main.cf files of two relays in a temporary folder, a list file
and an access map, a fake mail relay; the format, then an add and a removal on the formatted list),
`python3 tests/test_mail_relay.py` (reading and changing the list, the format, the names) and the format's VM and
folder against vcsim in `tests/vmware/run_vmware_test.sh`.
