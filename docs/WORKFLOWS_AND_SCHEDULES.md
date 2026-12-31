# Workflows and schedules

A **workflow** chains job templates. Each arrow says when the next step runs:

- **Run on success**: only if the step before it succeeded.
- **Run on fail**: only if it failed.
- **Run always**: either way.

The checks *fail on purpose* when they find something. So "Run on fail" means "a problem was
found", and "Run always" means "whatever happened". A step also receives what the steps before it
published (**artifacts**). That is how the tickets step learns what the health check found.

This chapter first says which job makes the workflows, then how to build one by hand, then a catalog of ready-made
workflows for Linux, for Windows, and for both, and how to schedule them.

## The job makes them (1.107.0)

**AAP - set up job templates** makes 40 workflows with their templates: each step, each link, each approval
(name, timeout, description), each gate and its
`workflow_gate_var`, each step's answers, the dry runs before an approval (Check templates of their own), Prompt on
launch for Limit, the workflow's Variables and its survey ([SETUP_AAP.md](SETUP_AAP.md#create-the-job-templates-from-the-catalog)).

1. Launch **AAP - set up job templates** with Job type **Check**. It writes nothing. Each workflow says *WOULD CREATE*
   with every node and link, *already right*, *SKIPPED* with the reason, or one of the lines below.
2. Read the survey lines. A step's answers (`health_checks = daily`, `use_act`, `site_act_level`, `ts_area`) come from its
   template's survey. The job adds the questions that are missing to *Health check*
   ([SETUP_AAP.md](SETUP_AAP.md#step-6-the-first-job-template-health-check), and the ACT ones of
   [ADDING_ACT.md](ADDING_ACT.md#3-survey-questions)), *Troubleshoot* and *Windows health check*
   ([WINDOWS.md](WINDOWS.md#windows-health-check)): *would add survey
   question(s): use_act, site_act_level*. It never changes or takes off a question that is there. Read the *SKIPPED*
   lines too: each says what to add or tick.
3. Launch it again with Job type **Run**. It makes what Check said.
4. Then by hand, as before: who may approve (**Approve** on the workflow), the schedules (the table at the end), the
   notifications, and **Concurrent jobs** off where a section says so.

| What the job says | What it means |
|---|---|
| *left to another job* | the site portal's workflows (40, 44 to 51): **AAP - set up portal actions** makes them |
| *NOT MADE BY THIS JOB* | a workflow of yours has that name. Each field and node that differs is listed. It is left as it is; `aap_templates_overwrite: true` takes it over |
| *CHANGED BY HAND* | the job made it, and someone changed it since (a step set to Check to rehearse, a link moved). Listed node by node, left as it is; `aap_templates_overwrite: true` makes it again |
| *same steps, other name* | a workflow of yours runs the same steps under another name. It is not made twice. Rename yours (`aap_templates_rename_map`), or `aap_templates_create_alias: true` makes the catalog's beside it |
| *SKIPPED* | a step is not in AAP, runs another playbook, lacks the fixed Variables its node relies on (*Horizon - desktops check* without `horizon_desktops_mode: approval`), or does not take what its node gives (Prompt on launch for Job type). The reason is on the line |
| *FAILED* | AAP refused a read or a write for that workflow. The others go on; the job ends red. A survey AAP refused is written by the next Run |

- **Left by hand for now:** *VM - deploy from ServiceNow ticket (workflow)* - the build's binding to what was approved is being reviewed.
- **Never made:** workflow 37 and its Windows twin. *STIG - drift scan and upload* replaces them ([STIG_JOBS.md](STIG_JOBS.md)).
- **The survey** is written when the job makes the workflow. On a workflow already there (1.159.3), a question the
  catalog marks `append_to_existing: true` (only *Turn lockdown off for the run?* today) and the survey lacks is **added** (*added <variable>*; a Check run: *would add*) - no step by hand. A
  question there is never changed or taken off: your edits stay, and so do the choices that *VM - refresh the pick
  lists* writes. Another missing question is said (*its survey is yours, left as it is: it has no question ...*), never
  added. An added question is never required (its default answers it - *Turn lockdown off for the run?*:
  `false`), so a launch or a schedule that does not know it keeps working; a survey switched off by a person stays off (one
  this job made but could not turn on is turned on by the next run, read back). A workflow of
  your own under the catalog's name (*not ours*) is left as it is unless `aap_templates_overwrite: true`.
- **The site portal's label** goes only on the two STIG jobs, never on a step. To show another workflow on the portal,
  publish it with **AAP - set up portal actions** ([SITE_PORTAL.md](SITE_PORTAL.md)).
- **A dry-run template runs as Check only.** If launched as Run, `playbooks/workflow_dry_run.yml` stops it before it acts.
  Every step after an approval must use a Run template. *AAP - set up job templates* checks this when it builds or
  checks the workflow. The health checks of these workflows report only (`use_act` = `no`), and the
  container look after a deploy never fixes (*Service watch - check (approval only)*).
- **Never deleted:** a workflow, a template or a schedule. The job only makes a workflow's own nodes again, when it
  brings that workflow right.

The steps below are the manual way, kept for a workflow of your own.

## How to build any workflow, click by click

1. **Automation Execution → Templates → Create template → Create workflow job template**.
2. **Name** (e.g. `Daily health`), **Organization**.
   - **Inventory: leave it empty.** Each step then uses its own template's inventory, so one
     workflow can hold Linux and Windows steps. A workflow inventory only reaches steps whose
     template prompts for the inventory.
   - Tick **Prompt on launch** next to **Limit** if you want to pick hosts at launch.
   - Leave **Variables** empty: workflow variables override every step's own answers.
3. **Create workflow job template**. The **workflow visualizer** opens.
4. **The first step:** **Add step** → **Node type**:
   - *Job Template*: one of the templates (the usual case);
   - *Approval*: a person must click Approve (give it a **Timeout**);
   - *Workflow Job Template*: another workflow, as one step;
   - *Project Sync* / *Inventory Source Sync*: refresh the code or the inventory first.
   
   Pick the template, then fill in **this step's** answers:
   - **Survey answers**, e.g. `health_checks` = `daily`;
   - **Job type** `Check` for a dry run ([DRY_RUNS.md](DRY_RUNS.md));
   - a **Limit**.
   
   The wizard only offers what the template asks in its survey or has **Prompt on launch**
   ticked for. → **Finish**.
5. **Next steps:** hover over a box → **Add step and link** (the plus sign) → the node, and the
   **link type** (success / fail / always).
   - **Two things at once:** add a second first step with **Add step**. Both start together.
   - **Two arrows into one step:** open the step → **Convergence**: *Any* runs it when one
     parent finishes as linked, *All* waits for all of them.
6. **Save** (top right). Closing without saving throws the graph away.
7. **Try it:** launch it once with the risky steps set to `Check` (step 4), then set them back.

**Who may approve:** open the workflow → **User Access** (or **Team Access**) → **Add roles** →
**Approve**. Pending approvals are in **Automation Execution → Administration → Workflow
Approvals**, and in the workflow job's view.

**Which templates fit where:**

| Template | Fails when | Publishes (for the next step) | Typical next step |
|---|---|---|---|
| Health check / Windows health check | a finding (`site_fail_on`), or ACT proposes a fix | the findings (`site_health`) | ServiceNow tickets (**always**); an approval (**on fail**) |
| Certificate report / Windows certificate report | a certificate expires soon | the findings | ServiceNow tickets (**always**) |
| POA&M status | an item is overdue / due soon | the findings | ServiceNow tickets (**always**) |
| STIG drift report | a host drifted from its checklist, or fails a rule it passed last time | the findings | ServiceNow tickets (**always**) |
| STIG recheck - check (`check_stig_update_workflow: true`) | reviews to write to STIG Manager (NEEDS APPROVAL) | the reviews (`stigman_update_plan`) | the gate (**on fail**), an approval, then STIG Manager - update |
| Network performance report | loss, latency, a refused port, drops or an OCSP responder over its limits | the findings | ServiceNow tickets (**always**) |
| [Linux - join IdM](IDM_JOIN.md) | a prerequisite, enrollment or proof fails | per-host job output | Check first, then Run on demand |
| Troubleshoot / Windows troubleshoot | never for findings (a look, not a verdict) | the findings | a health check, tickets if you want them |
| Patch hosts / Windows patch | a host fails, or its services do not come back | - | a health check (**always**) |
| Apply approved ACT fix | the problem is still there | the findings of the re-check | ServiceNow tickets (**always**) |
| Service watch - check | a container is down (NEEDS APPROVAL) | the fix to approve (`service_watch_fix`) | the gate (**on fail**), then an approval |
| ServiceNow tickets | problems exist (it opened or updated tickets) | - | - (the end) |

## Adding ACT to a workflow: what "on fail" means, and where `site_act` goes

**You do not add `site_act` to the workflow.** There is no ACT template and no ACT box. ACT runs
**inside the check job**. The check playbooks (Health check, Troubleshoot, Database health, Service
watch) already include `roles/site_act` - the Windows ones not yet ([WINDOWS.md](WINDOWS.md),
"Not in this release") - and it runs when that job's answers say
`use_act` = `yes`, at the level in `site_act_level`. In the workflow you only give the check box
those two answers.

**"On fail" is the check job's own result.** Nothing extra is checked. The check playbook decides
by itself, against its thresholds (the role defaults and your `group_vars`: disk full %,
certificate days, ...). The check box ends **red** when:

- it found a problem at or above `site_fail_on` (default: `critical` and `warning`), or
- ACT (`diagnose`) proposed a fix that waits for a person: `NEEDS APPROVAL ... ACT proposes:
  <commands>`, or
- a host could not be checked (sudo failed, the job stopped on it), or no host at all could be
  reached. One host that cannot be reached does not make it red: it is listed as NOT REACHED and gets
  its "no result" ticket (`site_unreachable_fails: true` = red, as before).

A **Run on fail** link from the check box therefore leads to the approval. **Run on success**
means the check box ended green; **Run always**, either way.

| Box | Link into it | Runs when |
|---|---|---|
| 1. Health check (`use_act` = `yes`, `site_act_level` = `diagnose`) | (start) | always |
| 2. Approval | **Run on fail**, from 1 | the check job ended red |
| 3. Apply approved ACT fix | **Run on success**, from 2 | a person clicked Approve |
| 4. ServiceNow tickets | **Run always**, from 1 and from 3 | after the check, and after the fix |

The steps in words:

1. **Health check** box: answers `use_act` = `yes`, `site_act_level` = `diagnose`. This needs
   those two survey questions on the template ([ADDING_ACT.md](ADDING_ACT.md), step 3).
2. **Approval** box, **Run on fail** from 1.
3. **Apply approved ACT fix** box (`playbooks/act_fix_approved.yml`), **Run on success** from 2.
   It needs no answers: AAP hands it ACT's proposed commands from the health check job, and it
   runs exactly those.
4. **ServiceNow tickets** boxes, **Run always**, from 1 and from 3.

The approver opens the health check job and reads `ACT | what ACT says` and the red `NEEDS
APPROVAL` line. If there is no such line (the job is red because of findings ACT had no fix for),
there is nothing to approve: **Deny**. Approving does no harm either: the
apply step skips every host with nothing approved.

**Without approvals:** `site_act_level` = `self-heal` with the fixes you allow in `site_act_allow`.
ACT applies those itself, inside the check job, and the checks run again. Then the workflow is
simply `[Health check] --Run always--> [ServiceNow tickets]`.

**A playbook of your own** gets ACT in the **playbook**, not in the workflow: it includes
`site_findings` (start, your check), then `site_act`, then `site_findings` report. See
[ADDING_ACT.md](ADDING_ACT.md), "Use ACT in a playbook of your own". Its job template then gets
the same two survey questions, and it fits the same workflow.

## The gate: the approval only when the check has a plan (1.67.0)

A check fails **on purpose** when something waits for the approval. It can also fail on an **error**: an empty folder,
a share refused, a host down. A **Run on fail** link cannot tell the two apart, so an error used to reach the approval
too, and Approve then ran the apply step with nothing to do. The gate step tells them apart.

```workflow
[check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: the check's plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[apply]
```

- **The gate** (`playbooks/workflow_gate.yml`) runs on the controller, with no credential. It reads the plan the check
  handed on, named by `workflow_gate_var`.
- **A plan** (a list or a mapping with something in it): the gate ends green, and the approval comes.
- **No plan:** the gate ends red with `The check failed for another reason - open the check job; nothing to approve.`
  The workflow ends there. Open the check job for the error.

**Mail relay (38, version 1.180.1)** uses a gate after a successful plan. *AAP - set up job templates*
sets `workflow_gate_var: mail_relay_plan` and `workflow_gate_no_change: true` on all three gate nodes.
An empty result sends the red gate to *Workflow end - nothing to approve* on failure. It prints
`Nothing to approve: the check found nothing to change - see step 1.` and ends the workflow green.
A failed plan has no outgoing failure link and leaves the workflow red.

**Your own workflows: the job does it (step 103).** The job *AAP - add workflow gates*
(`playbooks/aap_workflow_gates.yml`) puts the gate into the workflows you built by hand, whatever their names.

- It knows a check by its job template's **playbook**, never by its name. The table below says which plan each one
  hands on.
- It adds the gate node and its two links, then removes the one **Run on fail** link from the check to the approval.
  Every other node and link stays, and no node is deleted.
- A workflow already gated is left alone. Running it twice changes nothing.
- A playbook it does not know before an approval is listed and left as it is. Name its plan in `aap_gates_checks`
  (`{our_check.yml: our_check_plan}`) to have it gated too.
- It makes the template *Workflow gate - has a plan* when AAP has none of that name.

1. **Templates > Create template > Create job template:** `AAP - add workflow gates`, playbook
   `playbooks/aap_workflow_gates.yml`, any inventory, the credential **Red Hat Ansible Automation Platform** of an AAP
   user with **Admin** on the workflows. No Limit. Tick **Prompt on launch** next to **Job type**: step 3 launches it as
   Check.
2. **Variables:** copy `aap/extra_vars/aap_workflow_gates.yml`. Set `aap_gates_project` and `aap_gates_inventory` (they
   make the gate template, if it is not there yet). Leave `aap_gates_workflows: []` for every workflow, or name some:

```yaml
aap_gates_workflows: ["Linux - fapolicyd*", "STIG Manager*"]   # names, ids or patterns (* and ?, any case)
```

3. Launch it with Job type **Check**. It writes nothing, and lists each workflow: *WOULD GATE*, *ALREADY GATED*,
   *UNKNOWN CHECK*, *NOT A CHECK->APPROVAL*, *NO GATE (ACT'S FIX)*, with each check and its approval.
4. Launch it with Job type **Run**. Success looks like this: each workflow it changed says *GATED NOW*, with the check,
   the approval and the `workflow_gate_var` it set.
5. Open one changed workflow in the visualizer: check → (on fail) *Workflow gate - has a plan* → (on success) the
   approval.

**Adding it to a workflow by hand** (the same, click by click):

1. Make the job template once: **Name** `Workflow gate - has a plan`, **Playbook** `playbooks/workflow_gate.yml`, any
   inventory, no credential. Tick **Prompt on launch** next to **Variables**.
2. In the workflow visualizer, remove the **Run on fail** link from the check to the approval.
3. Hover over the check → **Add step and link** → *Job Template* `Workflow gate - has a plan`, link type **On fail**.
   In the step's **Variables**, type the line from the table below, e.g. `workflow_gate_var: stigman_update_plan`.
4. Hover over the gate → **Link** to the approval, link type **On success**. **Save**.

| Workflow | `workflow_gate_var` |
|---|---|
| 29. Certificate install (and its Windows twin) | `cert_install_plan` |
| 30. Fix broken desktops | `horizon_desktops_fix` |
| 36. fapolicyd | `fapolicyd_workflow_plan` |
| 37. STIG Manager updated (Linux and Windows) | `stigman_update_plan` |
| 39. vCenter and ESXi certificate install | `vmware_cert_install_plan` |
| 53. ESXi certificate install over SSH | `vmware_esxi_ssh_install_plan` |
| 40. Checklists imported into STIG Manager | `stigman_update_plan` |
| 11. Service watch (its approval) | `service_watch_fix` |
| 52. Auditd tuning | `auditd_tuning_workflow_plan` |
| 46 to 51 (the site portal's fixes) | each its own, in `roles/site_portal_stack/files/workflows.yml` |

- *AAP - set up portal actions* builds 40 (and the portal's workflows) with the gate already in place.
- **Workflow 5 (ACT's fix) has no gate.** Its check hands on ACT's analysis for every host, a plan or not. Its apply
  step skips every host with nothing approved, so Approve does no harm there.
- The workflows whose approval follows a **Run on success** link (19, 26, 27, 31, 41, 42) need no gate: a plan with
  an error fails, and the approval never comes.

## Linux workflows

### 1. Daily health

<!-- figure:wf_daily -->

```text
[Health check]  health_checks = daily
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Health check | `health_checks` = `daily` | (start) |
| 2 | ServiceNow tickets | none | **Run always**, from step 1 |

**Why "always".** The tickets step opens tickets for what failed, and also notes the tickets of
problems that cleared. That needs the healthy runs too. It fails when problems exist, so the
workflow shows red until they are fixed.

**Schedule:** every day at 06:00.

### 2. Weekly compliance

Three independent chains in one workflow. Add each first box with **Add step** (not "Add step
and link"), so they all start together:

<!-- figure:wf_weekly -->

```text
[Health check]  health_checks = weekly
   |  Run always
   v
[ServiceNow tickets]

[Certificate report]
   |  Run always
   v
[ServiceNow tickets]

[POA&M status]
   |  Run always
   v
[ServiceNow tickets]
```

Give each chain **its own** tickets box. A box with two parents gets only one parent's findings:
the artifacts overwrite each other.

The `weekly` set includes the trust check (a compromised or dropped CA still trusted somewhere on the
host). For the one table of every store on every Linux host, add a fourth chain, *Trust store
report* -> *ServiceNow tickets*, or run that template on demand. vCenter and the ESXi hosts have their
own report, *VMware - trust store report*, which does not feed tickets ([TRUST_STORES.md](TRUST_STORES.md)).

**Schedule:** Mondays at 07:00.

### 3. Patch with checks

<!-- figure:wf_patch -->

```text
[Health check: pre]  disk, mounts, services
   +-- Run on fail -->  [ServiceNow tickets]
   |  Run on success
   v
[Approval: patch?]
   |  Run on success
   v
[Patch hosts]
   |  Run always
   v
[Health check: post]  health_checks = daily
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Health check | `health_checks` = `disk`, `mounts`, `services`, `use_act` = `no` | (start) |
| 2 | *Approval* | Name `Patch these hosts now?`, **Timeout** 8 hours | **Run on success**, from 1 |
| 3 | Patch hosts | `patch_security_only` as you like; `automatic_restarts` (see below); `patch_serial` (hosts at a time) and `patch_snapshot` (a VMware snapshot before each host: [RUNBOOKS.md](RUNBOOKS.md#snapshot-before-patching)) as you like | **Run on success**, from 2 |
| 4 | Health check | `health_checks` = `daily`, `use_act` = `no` | **Run always**, from 3 |
| 5 | ServiceNow tickets | | **Run always**, from 4 |
| 6 | ServiceNow tickets | | **Run on fail**, from 1 (tickets for what the pre-check found) |

**Why these links:**

- **Healthy first.** Patching a host that is already failing makes the next problem impossible
  to diagnose. The pre-check must pass before anyone is asked. **If any one host fails it, the
  whole run stops before the approval and no host is patched.** Fix that host (the ticket says
  what is wrong), or launch again with a Limit that leaves it out. Warnings count too while
  `site_fail_on` includes `warning`. A disk at 86% blocks patching, so clear it before the
  maintenance window.
- **A person approves.** The approval step waits (up to its **Timeout**). Deny, or no answer,
  stops the workflow and nothing is changed.
- **Always check after.** The post-check runs whatever happened in patching, so a half-patched
  host is still reported.

**No automatic restarts** unless you ask for them. Patching installs the updates; a host that then
needs a reboot is **not** rebooted, and the job says so. The post-check's `patching` finding
("reboot needed") keeps it visible until someone reboots it. To let the job reboot hosts that
need it, give step 3 `automatic_restarts` = `yes`. Add a survey question for it on the Patch
hosts template (*Multiple Choice*, `no` / `yes`, default `no`), or put `automatic_restarts: true`
in the step's variables. Hosts in `patch_never_reboot_groups` are never rebooted either way.

**Snapshots before patching:** with `patch_snapshot: true` on step 3, each VM gets a snapshot
named `patching` right before it is patched. Delete them a few days later, once the patching is
proven: workflow 19 (snapshot cleanup) with `vm_snapshot_cleanup_name_words: [patching]`.

**Launch** with **Limit** `patch_hosts`, or one group at a time (`stigman` this week,
another group next week). **Schedule:** monthly, in your maintenance window, for
example the second Wednesday at 20:00. The approval then waits for the on-call person.

### 4. Patch with a dry run first

The same as 3, but the approver sees exactly what will be installed before approving. Since 1.74.0 the dry run
also sends its report, `DRY RUN - Patch hosts`, with the hosts it could not patch ([RUNBOOKS.md](RUNBOOKS.md#the-report-1740)).
It stays green, so the approval follows it:

```workflow
[Health check: pre]             health_checks = disk, mounts, services
    |  Run on success
[Patch hosts (dry run)]         Job type = Check (the template): what it would install
    |  Run on success
[Approval]                      "Install what the dry run listed?"
    |  Run on success
[Patch hosts]                   Job type = Run
    |  Run always
[Health check: post]            health_checks = daily
    |  Run always
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Health check | `health_checks` = `disk`, `mounts`, `services`, `use_act` = `no` | (start) |
| 2 | Patch hosts (dry run) | (Job type `Check` on the template itself) | **Run on success**, from 1 |
| 3 | *Approval* | Name `Install what the dry run listed?`. Description: `Open the "Patch hosts" dry-run job: it lists every package per host.` | **Run on success**, from 2 |
| 4 | Patch hosts | **Job type** `Run`; `automatic_restarts` as you decide | **Run on success**, from 3 |
| 5 | Health check | `health_checks` = `daily`, `use_act` = `no` | **Run always**, from 4 |
| 6 | ServiceNow tickets | | **Run always**, from 5 |

The dry run is its own template, *Patch hosts (dry run)*, Job type **Check** on the template itself (1.107.0). A node's
Job type is not enough: once the template stops prompting for it, AAP runs the node as the template says - it would
patch before the approval. *AAP - set up job templates* makes it; by hand: a copy of *Patch hosts* with Job type Check.

### 5. Fix with approval (ACT)

For when you use ACT. See [ADDING_ACT.md](ADDING_ACT.md) for the three levels.

<!-- figure:wf_act -->

```text
[Health check]  use_act = yes; site_act_level = diagnose
   +-- Run always -->  [ServiceNow tickets]
   |  Run on fail
   v
[Approval: apply ACT's fix?]
   |  Run on success
   v
[Apply approved ACT fix]
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Health check (with the ACT survey questions) | `use_act` = `yes`, `site_act_level` = `diagnose` | (start) |
| 2 | ServiceNow tickets | | **Run always**, from 1 |
| 3 | *Approval* | Name `Apply the fix ACT proposed?`, **Timeout** 30 minutes. Description: `Read ACT's report and the NEEDS APPROVAL line in the health check job first.` | **Run on fail**, from 1 |
| 4 | Apply approved ACT fix | | **Run on success**, from 3 |
| 5 | ServiceNow tickets | | **Run always**, from 4 (notes the tickets whose problem the fix cleared) |

**Caveat: not yet proven in a live AAP.** The whole approve-and-fix path depends on the check
job's result (the proposed commands) reaching the apply job through the Approval node. The
playbooks were tested on their own, but that hand-over inside AAP itself has not been run
end to end. Rehearse it first with the dry run below, and read
[SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md) (Part 9) if the apply job says `Nothing to apply`.

The approver reads, in the health check job, `ACT | what ACT says` (root cause, evidence, the fix)
and the red `NEEDS APPROVAL ... ACT proposes: <command>` line. **That exact command** is all the
apply step can run: it runs it itself (no model, no key), stops at the first command that fails,
and runs the same checks again. The tickets carry ACT's analysis too.

**Rehearse it: see ACT's fixes, change nothing.**

- **One job, no workflow.** Launch **Health check** (or **Troubleshoot**) with `use_act` = `yes`
  and `site_act_level` = `diagnose`. ACT investigates with read-only commands and proposes fixes;
  every change is refused. The job ends red with `NEEDS APPROVAL ... ACT proposes: <commands>`:
  that list is what would run. Nothing on the host changed.
- **The whole workflow, as a dry run.** On the **Apply approved ACT fix** template (and *Service
  watch - apply approved fix*) tick **Prompt on launch** next to **Job type**. In the workflow
  visualizer click the apply box → **Edit** (pencil) → **Job type** `Check` → **Save**. Now run
  the workflow and approve: the apply job prints
  `DRY RUN on <host>: approved, and would run: <commands>. Nothing was changed (Check mode).`
  and ends green. When you trust it, set that node's **Job type** back to `Run`.

### 6. Security posture (weekly)

The STIG-related checks, and the POA&M list, with tickets:

```workflow
[Health check]  selinux, fapolicyd, auditd, accounts
   |  Run always
   v
[ServiceNow tickets]

[POA&M status]
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Health check | `health_checks` = `selinux`, `fapolicyd`, `auditd`, `accounts` | (start) |
| 2 | ServiceNow tickets | | **Run always**, from 1 |
| 3 | POA&M status | | (start, with **Add step**) |
| 4 | ServiceNow tickets | | **Run always**, from 3 |

**Schedule:** Wednesdays 07:00. Use it instead of the `weekly` set in *Weekly compliance* if your
security team wants these on their own day.

### 7. Certificate watch (daily)

Certificates expire on a day, not in a week:

```workflow
[Certificate report]
   |  Run always
   v
[ServiceNow tickets]
   |  Run always
   v
[Certificate renewal - CSRs]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Certificate report | | (start) |
| 2 | ServiceNow tickets | | **Run always**, from 1 |
| 3 | Certificate renewal - CSRs (optional) | | **Run always**, from 2 |

**Schedule:** every day 06:30. Put `check_certs_warn_days` (survey, 30) on the **workflow**, so every
step uses the same number. Tickets then start a month ahead. The de-duplication keeps it to one ticket
per certificate.

**Step 3** makes a new key and a CSR on the host for each certificate that expires (in a file, on a port,
in a keystore - never the trust store's), and attaches
the CSR to that certificate's ticket from step 2 ([RUNBOOKS.md](RUNBOOKS.md), "Certificate renewal").
It must be **Run always**: steps 1 and 2 are red on purpose while certificates expire. Hosts in
`cert_skip_hosts` or `cert_skip_groups` (Satellite) are left out of every step: set them in `all.yml`,
or on the workflow, so every step gets them.

**No incidents** (`cert_renew_servicenow: catalog` - the CSRs ordered from the PKI's catalog item): leave
step 2 out and link step 3 to step 1, **Run always**
([CERT_RENEWAL_CATALOG.md](CERT_RENEWAL_CATALOG.md)).

**Install the issued certificates** (with the catalog item): workflow 29, after this one.

**Network devices:** *Network device certificate renewal* on its own, daily - it reads the devices, opens
the incidents and emails the report ([NETWORK_CERTS.md](NETWORK_CERTS.md)). **A dashboard:** with
`cert_inventory_files` or `cert_inventory_sql` in `all.yml`, each certificate report also writes every
certificate it read ([CERT_INVENTORY.md](CERT_INVENTORY.md)).

**Network configurations:** *Network config backup* on a daily schedule - a commit in the backups' repository
when a device changed, optionally an incident for it. A **load** as a workflow: *[Network config load]* as
**Check** → **Approval** → *[Network config load]* as **Run**, the change and its lines in the workflow's
survey: the approver sees the dry run's report - exactly what will be sent - before anything is. Click by
click: [NETWORK_CONFIG.md](NETWORK_CONFIG.md), "A load, with an approval".

### 29. Certificate install, with an approval (daily)

```workflow
[Certificate install - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: cert_install_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Certificate install - approved]
```

| Step | Template | Link |
|---|---|---|
| 1 | Certificate install - check | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: cert_install_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Install the certificates the check listed?`, **Timeout** 8 hours. Description: `Open the check job: its READY lines say what each one changes.` | **Run on success**, from 2 |
| 4 | Certificate install - approved (the check's inventory, no Limit) | **Run on success**, from 3 |

**Schedule:** every day 07:00, after workflow 7. The check reads each renewal's request in ServiceNow for the
certificate the PKI put there and fails on purpose when one is ready (`NEEDS APPROVAL`); nothing ready, it stays
green and the approval never comes. The install plans each one again, copies the old files aside, reloads the
service, checks the port, and puts the old files back if anything is wrong. Windows: the same with *Windows
certificate install - check / approved*. **A request opened by hand:** a workflow survey question
`cert_install_ritm` (not required) - launched with a RITM number, the check reads that request instead of each
renewal's own; the schedule leaves it empty. Everything else - what stays for a person, the restore:
[CERT_INSTALL.md](CERT_INSTALL.md).

(There is no workflow 35: the number was skipped, and the ones after it keep their numbers.)

### 36. fapolicyd, with an approval (daily)

```workflow
[fapolicyd - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: fapolicyd_workflow_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[fapolicyd - approved]
```

| Step | Template | Link |
|---|---|---|
| 1 | fapolicyd - check: Variables `fapolicyd_workflow: true`, `fapolicyd_since: yesterday`, and `fapolicyd_act: true` for ACT's explanation (the *ACT model key* credential) | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: fapolicyd_workflow_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Make the fapolicyd changes the check listed?`, **Timeout** 8 hours. Description: `Open the check job or its report: Changes to approve, and why.` | **Run on success**, from 2 |
| 4 | fapolicyd - approved (the same playbook, the check's inventory): Variables `fapolicyd_plan_only: true`, `fapolicyd_since: yesterday`; `fapolicyd_workflow` not set | **Run on success**, from 3 |

Both templates are `playbooks/fapolicyd.yml` with the *Machine* credential (sudo); tick **Prompt on launch** for
**Limit** on both, and on the workflow, to run it on some hosts only. **Schedule:** every day 07:00. The check reads
each host - what keeps fapolicyd down, what it blocked or would have blocked since yesterday, its rules - and when there
is something to change it hands **each host's own lines** to step 3 (`fapolicyd_workflow_plan`) and fails on purpose,
`NEEDS APPROVAL`; nothing to change, it stays green and the approval never comes. Approve, and step 3 makes each host's
lines - getting fapolicyd running first, then the rest; deny, and nothing changes.

The check's report says what Approve makes on each host (*Approve makes these*) and what it holds back (*Held back for
a person*). **Limit the workflow to the hosts that must run fapolicyd** (an inventory group, as its Limit or the
schedule's): it starts fapolicyd - permissive - on every host where it is installed and stopped.

A host where fapolicyd is down comes back by itself, one morning at a time: its trust files, `db_max_size`, enabled at
boot, started **permissive** (blocking nothing); then the trust entries and rules for what it would block, the rules
cleaned up; then, on the first quiet day, `permissive: 1 -> 0`. Held back for a person (the check's output and report say
which, and why): `permissive: 0 -> 1` on a running, enforcing host; a clean-up that blocks more on an enforcing host; and
`permissive: 1 -> 0` while fapolicyd is not running, still has would-be blocks, or such a clean-up to make first.

A dry run: deny at step 2 - or a copy of the workflow whose step 3 has **Job type Check** (tick Prompt on launch for Job
type on *fapolicyd - approved*). The audit log must still hold yesterday at 07:00 (`ls -l /var/log/audit/`); approve
within the day: step 3 reads the same window again. docs/RUNBOOKS.md, "fapolicyd".

### 37. STIG Manager updated, with an approval

**1.83.0:** replaced by **STIG - drift scan and upload**: Linux and Windows in one workflow, and missing assets made.
**AAP - set up job templates** makes it with every node linked ([STIG_JOBS.md](STIG_JOBS.md)). Delete this one when
the new one runs.

The STIG recheck's "update the review", written to STIG Manager after a person approves it.

```workflow
[STIG recheck - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stigman_update_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[STIG Manager - update]
```

| Step | Template | Link |
|---|---|---|
| 1 | STIG recheck - check: the *STIG recheck* playbook (`playbooks/stig_recheck.yml`) with Variables `check_stig_update_workflow: true` | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: stigman_update_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Write the reviews the check listed to STIG Manager?`, **Timeout** 8 hours. Description: `Open the check's report: Approve writes these reviews to STIG Manager.` | **Run on success**, from 2 |
| 4 | STIG Manager - update (`playbooks/stigman_update.yml`, its own *STIG Manager API* credential: the client that may write reviews) | **Run on success**, from 3 |

- **The check template:** a copy of *STIG recheck*, with the same inventory and credentials (the machine credential and
  the read-only *STIG Manager API*). Tick **Prompt on launch** for **Limit**.
- **Windows:** a second workflow of the same shape, with *Windows STIG recheck - check*
  (`playbooks/win_stig_recheck.yml`, the same Variable). It uses the same *STIG Manager - update* template.
- **The update template:** inventory any (it runs on the controller). Its only credential is the writing client's
  *STIG Manager API*.
- **What happens:** the check fails on purpose (`NEEDS APPROVAL`) when there is something to write, and hands the list
  on. With nothing to write it stays green, and the approval never comes. Approve, and step 3 writes exactly those
  reviews, each only if STIG Manager still has it as the check read it. Deny, and nothing is written.
- **A host with no asset** (0.72.0, Linux): add `check_stig_update_create_assets: true` to the check's Variables (and
  have `check_stig_stigman_collection` set): the check scans it in full and lists *NEW ASSET ...*; Approve creates it,
  with its STIG and the scan's answers. The update's client then needs **Manage** in that collection.
- **Schedule:** on demand after fixing hosts, or after patch night. Approve the same day, so few reviews change in
  between.
- **A dry run:** deny at step 2, or give a copy of the workflow a step 3 with **Job type Check** (tick **Prompt on
  launch** for Job type on *STIG Manager - update*).

Everything else, including what is written, the client and its grant: [STIG_DRIFT.md](STIG_DRIFT.md#updating-stig-manager-with-an-approval).

### 40. Checklists imported into STIG Manager, with an approval

Checklists (CKL, CKLB) you keep on a share - VMware's InSpec checklists too, which STIG Manager's own import rejects -
written into STIG Manager after a person approves them.

```workflow
[STIG Manager - import checklists - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stigman_update_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[STIG Manager - update]
```

| Step | Template | Link |
|---|---|---|
| 1 | STIG Manager - import checklists - check: the *STIG Manager - import checklists* playbook (`playbooks/stigman_ckl_import.yml`) with Variables `stigman_ckl_import_workflow: true` | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: stigman_update_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Write the checklists' reviews (and the new assets) to STIG Manager?`, **Timeout** 8 hours. Description: `Open the check's report: Approve writes these reviews to STIG Manager.` | **Run on success**, from 2 |
| 4 | STIG Manager - update (`playbooks/stigman_update.yml`, workflow 37's template: the client that may write reviews, **Manage** to create assets) | **Run on success**, from 3 |

- **The check template:** a copy of *STIG Manager - import checklists*, with the same credentials (the read-only *STIG
  Manager API* and *Windows file share*) and Variables (`stigman_ckl_import_src`, `stigman_ckl_import_collection`).
- **What happens:** the check fails on purpose (`NEEDS APPROVAL`) when there is something to write, and hands the list on;
  with nothing to write it stays green. Approve, and step 3 creates the new assets listed and writes exactly those reviews.
  Deny, and nothing is written.
- **Schedule:** on demand, after new checklists are on the share.
- **Survey (optional, 1.58.0):** `What should this run do?`, variable `stigman_ckl_import_mode`, Multiple Choice
  (single select) with `import`, `import and scorecard` and `scorecard`, default `import`. Put the same question on
  the check template and on the workflow. The workflow hands its answer to the check.
  - `import`: as above.
  - `import and scorecard`: the same, with the STIG compliance scorecard first in the check's report. An empty folder
    is then not an error: the check ends ok.
  - `scorecard`: the folder is not read. The check ends ok, nothing waits for an approval, step 3 does not run.
  - [CKL_IMPORT.md](CKL_IMPORT.md#the-stig-compliance-scorecard-1580).
- **The weekly scorecard (1.68.1):** the job *AAP - set up portal actions* makes the template *STIG - weekly scorecard*
  (`scorecard`, no approval) and its schedule, Monday 06:00 in `report_time_zone`. It sets `import` on this check
  template, unless the mode there is another one. Run it again after the update.

**As STIG Manager Watcher (0.76.0)** - the same workflow on a schedule, every 15 to 60 minutes, **Concurrent jobs** off.
On the check template's Variables, besides `stigman_ckl_import_workflow: true`:

```yaml
stigman_ckl_import_collection: Watcher      # the staging collection: a host found nowhere is created here
stigman_ckl_import_collections: ['*']       # a host's asset looked for in every collection - written to each that has the STIG
stigman_ckl_import_auto: existing           # reviews of assets that are there written by the check at once
stigman_ckl_import_move: true               # files done with moved to imported/<date>/ (the share's account: Modify)
```

The check then writes what is for assets that are there itself, and fails on purpose (`NEEDS APPROVAL`) only when a
new host waits to be created - the approval and step 3 as above. Its *STIG Manager API* credential is then the client
that writes (Full in the collections, as step 3's). With `stigman_ckl_import_auto: all` no approval is ever asked: run
the plain template on the schedule, no workflow. [CKL_IMPORT.md](CKL_IMPORT.md#switching-over-from-stig-manager-watcher).

Everything else - how a checklist's asset and STIG are found, what is written: [CKL_IMPORT.md](CKL_IMPORT.md).

**From the site portal (1.67.0):** its **Import checklists** button launches this workflow with
`stigman_ckl_import_mode` and `portal_requested_by`. Give the workflow **Prompt on launch** for **Variables**. The
approval still decides what is written. [SITE_PORTAL.md](SITE_PORTAL.md#aap-workflows).

### 33. STIG drift (weekly)

Has a server moved away from its STIG checklist since it was reviewed?

```workflow
[STIG drift report]
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | STIG drift report | `target`: the group to scan | (start) |
| 2 | ServiceNow tickets | | **Run always**, from 1 |

**Schedule:** weekly, e.g. Sunday 02:00 (a STIG scan takes a few minutes per host and some CPU), and once
after patch night. One incident per host with drift (a rule STIG Manager has as Not a Finding passed before and
fails now) or a new fail since an earlier scan; *Run always*, so the incident of a host that is clean again gets its note.
STIG Manager is only read. Click by click: [STIG_DRIFT.md](STIG_DRIFT.md), "Setting it up".

### 34. Network performance (hourly)

```workflow
[Network performance report]
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Network performance report | `target`: the group to measure from | (start) |
| 2 | ServiceNow tickets | `servicenow_min_severity: critical` (optional: the warnings stay in the report) | **Run always**, from 1 |

**Schedule:** hourly, **Concurrent jobs** off on the workflow. The trend - each path against the host's own
usual - needs a few runs before it says anything. When users say "the network is slow", launch the template
on its own with the group they use: the report shows where. [NETWORK_PERF.md](NETWORK_PERF.md).

### 38. Add or remove an SMTP relay whitelist address, with an approval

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

Two workflows with these steps: *Mail relay - add an IP* (Variables `mail_relay_action: add`, a survey with the IP
addresses - one, a subnet or several separated by commas - and the required comment) and *Mail relay - remove an IP*
(`mail_relay_action: remove`, the IP addresses). The plan emails the exact lines "waiting for approval"; nothing to
change ends the workflow green before approval. Started from Orchestrator: launch the workflow ([MAIL_RELAY.md](MAIL_RELAY.md)).
No schedule.

A third, *Mail relay - remove unused addresses*, has *Mail relay - unused addresses plan*
(`playbooks/mail_relay_unused.yml`) as its first step: it reads the relays' mail logs and plans the removal of the
addresses that sent no mail in six months; the approval and the apply step are the same
([MAIL_RELAY.md](MAIL_RELAY.md#remove-the-addresses-that-sent-no-mail)). No survey; a schedule if you like (twice a
year) - nothing unused stops it before the approval. *Mail relay - format the whitelist* (one address per line, each named) is a job of its own, run as Check
first.

### 8. Database watch: MariaDB and MySQL (hourly)

```workflow
[Database health - MariaDB / MySQL]
   |  Run always
   v
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Database health - MariaDB / MySQL | none; it targets `mariadb_hosts`, `mysql_hosts` and `database_hosts` by default (a **Limit** narrows it) | (start) |
| 2 | ServiceNow tickets | | **Run always**, from 1 |

The database template runs only the MariaDB / MySQL check (host installs and podman containers),
so it is quick and the database team can own it and its tickets ([MARIADB.md](MARIADB.md)).
Prefer to keep it in the general Health check? Use the *Health check* as step 1 with
`health_checks` = `disk`, `services`, `mysql` (`mariadb` and `database` are the same check) and a
**Limit** of your database group. The template *Database health* also supports `use_act=true`.

**Schedule:** hourly. It is quick, and a ticket comes within the hour of a problem.

### 9. Investigate a host (on demand)

One launch gives the troubleshooting commands, ACT's explanation and every check:

```workflow
[Troubleshoot]  ts_area; use_act = yes; site_act_level = explain
   |  Run always
   v
[Health check]  health_checks = all
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Troubleshoot | `ts_area` = `overview` (or asked at launch), `use_act` = `yes`, `site_act_level` = `explain` | (start) |
| 2 | Health check | `health_checks` = `all` | **Run always**, from 1 |

Give the workflow **Prompt on launch** for **Limit** and launch it with one host. No tickets: you
are already looking. Add `[ServiceNow tickets]` after step 2 (**Run always**) if you want them.

### 10. STIG Manager deploy with checks

**The template** *STIG Manager - deploy*: playbook `playbooks/stigman_deploy.yml`; the inventory with the
group `stigman`; credentials Machine (ssh + sudo), *STIG Manager database*, *TLS certificate* (and
*Container registry login (hosts)* when you pull with an account); **Prompt on launch** ticked for **Job
type** and **Show changes**, to try it as Check by hand. Its Variables: `aap/extra_vars/stigman_deploy.yml`. The
workflow's dry run is its own template, *STIG Manager - deploy (dry run)*, Job type Check and Show changes on the
template itself (1.107.0); the look after the deploy is *Service watch - check (approval only)*.

The images are checked first. On an air-gapped host they are loaded by hand: [ENCLAVES.md](ENCLAVES.md), section 5.

```workflow
[STIG Manager - deploy (dry run)]  Job type = Check (+ Show changes), on the template
    |  Run on success
[Approval]                      "Apply the changes the dry run listed?"
    |  Run on success
[STIG Manager - deploy]
    |  Run always
[Service watch - check (approval only)]  watch_mode: approval - it never fixes
    |  Run always
[Health check]                  health_checks = certs, services
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | STIG Manager - deploy (dry run) | (Job type `Check` and **Show changes** on the template itself) | (start) |
| 2 | *Approval* | `Apply the changes the dry run listed?`, **Timeout** 8 hours | **Run on success**, from 1 |
| 3 | STIG Manager - deploy | | **Run on success**, from 2 |
| 4 | Service watch - check (approval only): `watch_mode: approval` in its Variables, so a failed deploy is reported, never fixed | | **Run always**, from 3 |
| 5 | Health check | `health_checks` = `certs`, `services`, `use_act` = `no` | **Run always**, from 4 |

The dry run shows which files and units would change, and how. The approver approves only
changes they expected. (This dry run has not been tried on a real server yet: run step 1 on its
own once, on the test server, before you build the workflow.)

### 11. Service watch

The approval or self-heal workflow for containers: [SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md), Part 6.

```workflow
[Service watch - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: service_watch_fix
   |  Run on success
   v
[Approval]  "Approve the fix ACT proposed?", 30 minutes
   |  Run on success
   v
[Service watch - apply approved fix]
```

The job makes it with the gate (Part 6 shows the older shape, without it), the survey `watch_mode` and Prompt on
launch for Limit.

If you schedule it every 15 minutes, turn **off** "Enable concurrent jobs" on the workflow (edit the
workflow), because its approval waits up to 30 minutes: without that, a new run starts every 15
minutes while the last one still waits for a person.

### 42. Disk space and the tmp cleanup, with an approval

```workflow
[Linux - disk space report]
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Linux - tmp cleanup]
   |  Run on success
   v
[Linux - disk space report]
```

The report never fails (it is a report: filesystems and LVM thin pools at 85% amber, 90% red); its
email's last table is what the cleanup deletes after the approval - the old files of `/tmp` and
`/var/tmp` on a full filesystem, nothing else. The last step shows the space after it. **Schedule:**
every day 06:30, the workflow (or only the report, without the cleanup). Click by click:
[DISK_SPACE.md](DISK_SPACE.md#set-it-up).

### 43. STIG Manager availability, with tickets

```workflow
[STIG Manager - availability]
   |  Run always
   v
[ServiceNow tickets]
```

Every 5 to 15 minutes (**Concurrent jobs** off). The availability check is quiet while STIG Manager answers and fails
when it does not; *Run always*, so a run that finds it back reaches the tickets job too and the incident is resolved.
Add *STIG Manager - health* as a daily template of its own (or the same workflow's first node, every morning). For
ServiceNow's own availability no ticket (it is ServiceNow that is down): give *ServiceNow - availability* an email
**notification on failure** instead. Click by click: [STIGMAN_HEALTH.md](STIGMAN_HEALTH.md#set-it-up),
[AVAILABILITY.md](AVAILABILITY.md#set-it-up).

## Windows workflows

Build them the same way, with the Windows templates ([WINDOWS.md](WINDOWS.md)). The ServiceNow
tickets step is the same template as for Linux: it runs on AAP itself.

### 12. Windows daily health

```workflow
[Windows health check]  health_checks = daily
   |  Run always
   v
[ServiceNow tickets]
```

**Schedule:** every day 06:15.

### 13. Windows weekly compliance

```workflow
[Windows health check]  health_checks = weekly
   |  Run always
   v
[ServiceNow tickets]

[Windows certificate report]
   |  Run always
   v
[ServiceNow tickets]
   |  Run always
   v
[Windows certificate renewal - CSRs]
```

The last step is optional: a CSR for each of the server's own certificates that expires, on its ticket
([WINDOWS.md](WINDOWS.md#windows-certificate-renewal---csrs)).

**Schedule:** Mondays 07:15.

### 14. Windows patch with a dry run first

```workflow
[Windows health check: pre]     health_checks = disk, services
    |  Run on success
[Windows patch (dry run)]       Job type = Check (the template): Software Center's updates
    |  Run on success
[Approval]                      "Install what the dry run listed?"
    |  Run on success
[Windows patch]                 Job type = Run (automatic_restarts?)
    |  Run always
[Windows health check: post]    health_checks = daily
    |  Run always
[ServiceNow tickets]
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | Windows health check | `health_checks` = `disk`, `services` | (start) |
| 2 | Windows patch (dry run) | (Job type `Check` on the template itself) | **Run on success**, from 1 |
| 3 | *Approval* | `Install what Software Center offers (listed in the dry run)?`, **Timeout** 8 hours | **Run on success**, from 2 |
| 4 | Windows patch | **Job type** `Run`; `automatic_restarts` as you decide | **Run on success**, from 3 |
| 5 | Windows health check | `health_checks` = `daily` | **Run always**, from 4 |
| 6 | ServiceNow tickets | | **Run always**, from 5 |

**No automatic restarts** unless step 4 gets `automatic_restarts` = `yes`: the servers that need
a restart are listed, and the post-check's `patching` finding ("a restart is pending") keeps
them visible. **Schedule:** inside the servers' ConfigMgr maintenance window. Outside it,
ConfigMgr holds the updates and the patch step stops and says so.

### 15. ACT for Windows rollout

**The template** *ACT for Windows - install*: playbook `playbooks/win_act_install.yml`; your Windows
inventory and its **Machine (Windows)** credential; the execution environment your Windows jobs use;
**Prompt on launch** ticked for **Job type** and **Limit** ([WINDOWS.md](WINDOWS.md), "ACT on the
servers").

```workflow
[ACT for Windows - install (dry run)]  Job type = Check (the template)
    |  Run on success
[Approval]
    |  Run on success
[ACT for Windows - install]     Job type = Run
```

| Step | Template | Answers | Link |
|---|---|---|---|
| 1 | ACT for Windows - install (dry run) | (Job type `Check` on the template itself) | (start) |
| 2 | *Approval* | `Install or update ACT on these servers?`, **Timeout** 8 hours | **Run on success**, from 1 |
| 3 | ACT for Windows - install | **Job type** `Run` | **Run on success**, from 2 |

The dry run lists, per server, whether ACT would be installed, updated, or is already current.
Launch the workflow with a Limit (a group; tick **Prompt on launch** for Limit on the workflow too) to
roll out group by group. Run it again after every update of
this repository.

### 16. Windows: investigate a server (on demand)

```workflow
[Windows troubleshoot]  ts_area
   |  Run always
   v
[Windows health check]  health_checks = all
```

Launch with one server in the Limit.

## Linux and Windows together

### 17. Everything, every morning

One workflow, two independent chains (each first box added with **Add step**). Each step uses its
own template's inventory, so leave the workflow's Inventory empty:

```workflow
[Health check]  health_checks = daily
   |  Run always
   v
[ServiceNow tickets]

[Windows health check]  health_checks = daily
   |  Run always
   v
[ServiceNow tickets]

[Certificate report]
   |  Run always
   v
[ServiceNow tickets]
```

**Schedule:** every day 06:00. It replaces workflows 1 and 12, and the first two steps of 7 (keep 7 for its CSR step).

### 44. ACT - triage finding (on demand, from the site portal)

On Actions, **Ask ACT about a finding** explains a container, fapolicyd or event-log finding. The live Containers panel runs independently.

| Step | Template | Link |
|---|---|---|
| 1 | Triage - Windows target check, `playbooks/triage_windows_target.yml` on the controller, Windows inventory, Variables prompted, no Limit prompt or credential | Start |
| 2 | ACT - triage finding, `playbooks/act_triage_finding.yml` with the Linux machine credential | On failure of 1 |
| 3 | Windows ACT - triage finding, the same playbook with the Windows machine credential and `portal_triage_os: windows` | On success of 1 |

The check succeeds for an event-log finding whose target uses a Windows connection or shell in the Windows inventory. A failed check is expected for Linux findings. Both triage templates retain their OS and finding checks.

- **Both templates and the workflow:** **Prompt on launch** for **Variables** and **Limit**. Both templates have the
  *ACT model key* credential and a *Red Hat Ansible Automation Platform* credential (to read the reporting job).
- **What the portal sends:** `target` (also the Limit), `report_job`, `finding_id` and `portal_requested_by`. Never
  the finding's text: the job reads it back from `report_job`'s artifact `site_findings` (`roles/finding_ref`: this host's, of its kinds).
- **Never applies a fix.** A fix ACT proposes stays a separate, approved job.
- [SITE_PORTAL.md](SITE_PORTAL.md#aap-workflows).

### 45. STIG - recheck one host (on demand, from the site portal)

The site portal's **Recheck** button: the rules STIG Manager has Open or Not Reviewed, checked again on one host.

```workflow
[STIG recheck]
   |  Run always
   v
[Windows STIG recheck]
```

- **The two templates** you have (*STIG recheck*, *Windows STIG recheck*), with **Prompt on launch** for
  **Variables** and **Limit**. The workflow too.
- **What the portal sends:** `target` (also the Limit) and `portal_requested_by`. Each step passes over a host of the
  other kind without connecting.
- Read only: STIG Manager is not written. Workflow 37 updates it after an approval.
- [SITE_PORTAL.md](SITE_PORTAL.md#aap-workflows).

### 46. STIG - recheck and update STIG Manager (on demand, from the site portal)

```workflow
[STIG - recheck one finding]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stigman_update_plan
   |  Run on success
   v
[Approval]                       <-- Run on success, from the Windows step's own gate
   |  Run on success
   v
[STIG Manager - update]
```

The Windows side, beside it:

```workflow
[Windows STIG - recheck one finding]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stigman_update_plan
   |  Run on success
   v
[Approval]                       (the same approval as above)
```

| Step | Template | Link |
|---|---|---|
| 1 | STIG - recheck one finding (`playbooks/stig_finding_recheck.yml`, the Linux machine credential, STIG Manager API, AAP) | (start) |
| 2 | Windows STIG - recheck one finding (`playbooks/win_stig_finding_recheck.yml`, the Windows machine credential) | (start) |
| 3 | Workflow gate - has a plan, Variables `workflow_gate_var: stigman_update_plan` | **Run on fail**, from 1 |
| 4 | Workflow gate - has a plan, Variables `workflow_gate_var: stigman_update_plan` | **Run on fail**, from 2 |
| 5 | *Approval*: `Write this rule's review to STIG Manager?`, **Timeout** 8 hours | **Run on success**, from 3 and from 4 |
| 6 | STIG Manager - update (workflow 37's template) | **Run on success**, from 5 |

Each first step passes over a host of the other kind. The one that finds the rule passing fails on purpose (*NEEDS
APPROVAL*) and hands on its plan; its gate lets the approval come. Steps 1 and 2 have **Prompt on launch** for
**Variables** and **Limit**. [SITE_PORTAL.md](SITE_PORTAL.md#stig-actions).

### 47. STIG - fix one rule (on demand, from the site portal)

```workflow
[STIG - fix one rule]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stig_fix_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[STIG - fix one rule - apply]
   |  Run on success
   v
[STIG - recheck one finding]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stigman_update_plan
   |  Run on success
   v
[STIG Manager - update]
```

| Step | Template | Link |
|---|---|---|
| 1 | STIG - fix one rule (`playbooks/stig_fix_rule.yml`: the Linux machine credential, ACT model key, STIG Manager API, AAP) | (start) |
| 2 | Workflow gate - has a plan, Variables `workflow_gate_var: stig_fix_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Run the commands ACT proposed?`, **Timeout** 8 hours. Description: `Read the check job: the rule and the commands.` | **Run on success**, from 2 |
| 4 | STIG - fix one rule - apply (`playbooks/stig_fix_apply.yml`: the Linux machine credential, AAP) | **Run on success**, from 3 |
| 5 | STIG - recheck one finding (as in 46) | **Run on success**, from 4 |
| 6 | Workflow gate - has a plan, Variables `workflow_gate_var: stigman_update_plan` | **Run on fail**, from 5 |
| 7 | STIG Manager - update (workflow 37's template) | **Run on success**, from 6 |

Linux hosts only. The one approval covers steps 4 to 7. The review is written as the recheck finds it: Not a
Finding if the rule passes after the fix, Open again with today's date if it still fails (1.69.1,
`check_stig_update_refresh`). The second gate stops a recheck that failed for another reason. [SITE_PORTAL.md](SITE_PORTAL.md#fix-one-rule-workflow-47).

### 48. STIG - create the asset in STIG Manager (on demand, from the site portal)

```workflow
[STIG - recheck one finding]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: stigman_update_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[STIG Manager - update]
```

The scorecard's host not in STIG Manager: scanned in full, then after the approval its asset is created, with the
scan's answers as reviews. Approval: `Create the asset and write the scan's answers to STIG Manager?`, 8 hours. Linux
hosts only. [SITE_PORTAL.md](SITE_PORTAL.md#stig-actions).

### 49. Disk - clean up one full filesystem, from the site portal

The site portal's **Clean up** button plans one full Linux mount from the report job's `disk_full` finding.

```workflow
[Disk - plan a clean up]
   |  Run on success
   v
[Workflow gate - has a plan]  workflow_gate_var: disk_cleanup_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Disk - clean up one mount]
```

| Step | Template | Link |
|---|---|---|
| 1 | Disk - plan a clean up: `playbooks/disk_cleanup_plan.yml` | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: disk_cleanup_plan` | **Run on success**, from 1 |
| 3 | The approval | **Run on success**, from 2 |
| 4 | Disk - clean up one mount: `playbooks/disk_cleanup.yml` | **Run on success**, from 3 |

- **All templates and the workflow:** **Prompt on launch** for **Variables** and **Limit**. Machine credential (ssh and
  sudo) and *Red Hat Ansible Automation Platform* (to read the reporting job).
- Step 1 lists eligible tmp files, package cache, old journals, rotated logs, crash dumps and rotated audit logs.
  Check the audit warning, the estimated use after cleanup and the five biggest files left.
- The gate needs a nonempty `disk_cleanup_plan`. With nothing to clean, step 1 stops before approval.
- Step 4 checks the workflow, host, finding, rules and mount again. It cleans only the approved kinds.
  **Fixed** means use is below the warning level. Workflow 42 stays tmp only.
- [Limits, audit forwarding and SA-DISK codes](SITE_PORTAL.md#clean-up-workflow-49).

### 50. Service - restart one service, from the site portal

The site portal's **Restart** button on a `service_down` finding.

```workflow
[Service - look (Linux)]
   |  Run on success
   v
[Service - look (Windows)]
   |  Run on success
   v
[Workflow gate - has a plan]  workflow_gate_var: portal_service_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Service - restart (Linux)]
   |  Run on success
   v
[Service - restart (Windows)]
```

- **Four templates** of `playbooks/service_restart.yml`, with the Variables `portal_service_phase` (`look` or `restart`)
  and `portal_service_os` (`linux` or `windows`). Each step passes over a host of the other OS without connecting. Every link is **Run on success**.
- **Prompt on launch** for **Variables** and **Limit**, on the templates and the workflow.
- A service on `portal_restart_never` is refused in the look step, before the approval.
- **The gate** asks for an approval only when the look step handed on the service (`portal_service_plan`).
- [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd).

### 51. fapolicyd - allow one denial, from the site portal

The site portal's **Allow this** button on a `fapolicyd_deny` finding. The path of workflow 36, for that one denial.

```workflow
[fapolicyd - allow this: check]
   |  Run on success
   v
[Workflow gate - has a plan]  workflow_gate_var: fapolicyd_workflow_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[fapolicyd - allow this: approved]
```

- **Two templates** of `playbooks/fapolicyd_allow.yml`; the second has the Variables `portal_fapolicyd_phase: approved`.
- The check hands on one line (`fapolicyd_workflow_plan`, this host). The approved job refuses any other line.
- **The gate** asks for an approval only when that line exists. With none, the check has already stopped.
- [SITE_PORTAL.md](SITE_PORTAL.md#disk-services-and-fapolicyd).

## VMware workflows

The VMware templates run on the AAP side against vCenter: no Limit, and each uses its own
template's credentials ([VMWARE.md](VMWARE.md)).

### 18. VMware daily checks: health, alarms, then ACT's analysis (daily)

```workflow
[VM - health report]
   |  Run always
   v
[VM - alarms report]
   |  Run always
   v
[VM - alarms ACT analysis]
```

**Always**, not On success: a report is red when `vm_health_fail` / `vm_alarm_fail: true` is set,
and the next step should run anyway. The health report covers every datacenter, cluster and host
(HA, DRS, vCLS, hardware); the alarms report the alarms and the day's events; the analysis ACT's
likely cause and fix for each. Each step sends its own email (`report_email_to` on each template, or
a workflow survey question `report_email_to` for all). **Schedule:** every day 06:00. Only the
analysis is wanted? Schedule `VM - alarms ACT analysis` on its own: its email lists every problem.

### 19. Snapshot cleanup with approval

```workflow
[VM - snapshot report]
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[VM - snapshot cleanup]
```

Click by click, with the survey and the dry run: [VMWARE.md](VMWARE.md), "Snapshots".

### 26. Delete picked snapshots, with approval (on demand)

The workflow's survey: tick the snapshots. Its choices come from *VM - refresh the pick lists*, on a
schedule every 30 minutes.

```workflow
[VM - delete picked snapshots]  the plan: what will be deleted
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[VM - delete picked snapshots]  exactly the plan
```

The **same** job template twice. Its survey question `vm_snapshot_picks` (Multiple choice, multiple
select) is on the **workflow** - inside a workflow only the workflow's survey is asked, and an
approval takes no input, so the picking is at launch. The first run plans (it never deletes inside a
workflow), the approval reads that plan, the second run deletes exactly what it listed, each snapshot
checked again live. Nothing left that can be deleted = the plan step fails and the workflow stops.
Click by click: [VMWARE.md](VMWARE.md), "Pick lists".

### 27. Restart picked (or hung) VMs, with approval (on demand)

The workflow's survey: tick the VMs, and How (guest or hard).

```workflow
[VM - restart picked VMs]  the plan: what will be restarted
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[VM - restart picked VMs]  exactly the plan
```

As 26, with `vm_reboot_picks` and `vm_power_mode` (`guest` / `hard`) on the workflow's survey. For a
service desk list of **hung** VMs (no heartbeat, or VMware Tools not running): the refresh with
`vm_pick_reboot_only_hung: true`, and How = `hard` - a guest restart needs VMware Tools running. Never
the AAP server or a protected VM, whatever is picked.

### 20. ESXi security settings (nightly)

No workflow needed: a schedule on the `ESXi - security settings` template, every day at 00:00 in
**your** time zone ([VMWARE.md](VMWARE.md), "ESXi security settings").


### 22. vSphere capacity planning (weekly)

No workflow needed: a schedule on `VM - capacity planning`, e.g. every Monday at 07:00. One
template per cluster (`vm_capacity_clusters`) gives each cluster's owners their own report
([VMWARE.md](VMWARE.md), "Capacity planning").

### 23. VMs created this week (weekly)

No workflow needed: a schedule on `VM - VMs created report`, every Friday at 12:00 in your time zone
(Repeat frequency *Week*, on *Friday*). It reports the VMs created in the 7 days up to the run
([VMWARE.md](VMWARE.md), "VMs created").

### 25. vCenter and ESXi certificates (weekly)

No workflow needed: the `VMware - certificate renewal` template opens the incidents and attaches the
CSRs itself. A schedule on it, e.g. every Monday at 07:00 in your time zone - and, if you want the list
by email without tickets, one on `VMware - certificate report` ([VMWARE.md](VMWARE.md),
"Certificates of vCenter and the ESXi hosts").

### 39. vCenter and ESXi certificate install, with an approval

```workflow
[VMware - certificate install - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: vmware_cert_install_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[VMware - certificate install - approved]
```

| Step | Template | Link |
|---|---|---|
| 1 | VMware - certificate install - check | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: vmware_cert_install_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Install the VMware certificates the check listed?`, **Timeout** 8 hours. Description: `Open the check job: its READY lines say what each one changes - vCenter's own may restart its services.` | **Run on success**, from 2 |
| 4 | VMware - certificate install - approved | **Run on success**, from 3 |

For an existing 1.148.4 workflow, follow the [manual survey migration](VMWARE.md#upgrade-the-install-workflow-survey-from-11484) before launching with the directory source. Setup preserves the existing survey.

**Survey** on the workflow: `Certificate source (servicenow or directory)` -> `vmware_cert_install_source` (default `servicenow`), `Request (RITM) with the issued certificate (for servicenow source)` -> `vmware_cert_install_ritm` (Text), `Target ESXi host or vCenter names (exact, for directory source)` -> `vmware_cert_install_for`, `Directory or SMB share path (for directory source)` -> `vmware_cert_install_dir`, and `Exit maintenance mode after install?` -> `vmware_cert_install_exit_maintenance` (default `true`). Launch it with the RITM that *VMware - certificate request* printed (or `source=directory` pointing at the `<dir>/<host>/` folder), once the PKI has issued the certificate. **Schedule** (later, when you want it automatic): `vmware_cert_install_search: true` on the check template, the question not required, every day e.g. 07:30 - with the weekly renewal ordering from the catalog (`cert_renew_servicenow: catalog`).
The check verifies the certificate (public key vs CSR, SANs/CN, validity, and DoD CA chain) and fails on purpose when one is ready (`NEEDS APPROVAL`); the install puts the hosts' certificates in place, verifies the served TLS fingerprint, and exits maintenance mode when connected and healthy (when the request job entered maintenance mode), then vCenter's own - before vCenter 8.0 Update 2 its services restart, so approve that one when vCenter may be away 10 to 20 minutes. Everything else: [VMWARE.md](VMWARE.md#installing-the-issued-certificates-of-vcenter-and-the-esxi-hosts-with-an-approval).

### 53. ESXi certificate install over SSH, with an approval

```workflow
[VMware - ESXi certificate install over SSH - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: vmware_esxi_ssh_install_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[VMware - ESXi certificate install over SSH - approved]
```

| Step | Template | Link |
|---|---|---|
| 1 | VMware - ESXi certificate install over SSH - check | (start) |
| 2 | Workflow gate - has a plan (`playbooks/workflow_gate.yml`, no credential, **Prompt on launch** for **Variables**): this step's Variables `workflow_gate_var: vmware_esxi_ssh_install_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Install the ESXi certificates the check listed (over SSH)?`, **Timeout** 8 hours. Description: `Open the check job: its READY lines say what each host gets - hostd and vpxa restart; a failure puts the old certificate back.` | **Run on success**, from 2 |
| 4 | VMware - ESXi certificate install over SSH - approved | **Run on success**, from 3 |

**Survey** on the workflow: `Turn SSH off when done?` -> `vmware_esxi_ssh_off_after` (`true`, `false`; default `true`);
`Turn lockdown off for the run?` -> `vmware_esxi_lockdown_off_for_run` (`false`, `true`; default `false` - 1.159.3: normal
lockdown off through vCenter for the run, back to normal at the end; strict never). The
certificates come from the share's inbox, matched to the hosts by public key - nothing to name. The CSRs were made by
*VMware - ESXi CSR over SSH*; the whole flow: [VMWARE.md](VMWARE.md#esxi-certificates-over-ssh-the-csr-on-the-host-the-install-after-an-approval).
**AAP - set up job templates** makes the workflow with the gate and the survey (on a workflow already there it adds a
missing question, e.g. *Turn lockdown off for the run?*).

### 54. Grow a Linux volume (approved)

**Linux - volume layout check** → **Grow the selected Linux volume?** (approval, 8 hours)
→ **Linux - grow volume** → **Linux - volume layout check**. Each link runs on success.
The approval's description: Review the check job's host, mount, shared space and commands before approving.
The portal fills the survey from one host and its selected volume. The grow step verifies
the workflow's `lvm_binding` before making changes. See [Grow a Linux volume](LVM_GROW.md).

### 55. VM - resize (approved)

**VM - resize - check** → **Resize exactly these VMs now?** (approval, 24 hours)
→ **VM - resize - apply**. Each link runs on success.
Review the old and new sizes, downtime, warnings and refused VMs in the check job.
The survey carries the Right-sizing selection and requester. The change starts immediately
after approval. See [Resize VMs](VM_RESIZE.md) for permissions and recovery.

### 21. NetApp ONTAP health (daily)

No workflow needed: a schedule on the `NetApp ONTAP health report` template, e.g. every day at
06:00 in your time zone ([NETAPP.md](NETAPP.md)). With `ontap_report_fail: true` the job turns **red** when it finds a problem: put a notification on the template (its **Notifications** tab: on failure) to hear about it. The *ServiceNow tickets* job does not take this report's results - it only works after the checks that hand it findings ([JOB_TEMPLATES.md](JOB_TEMPLATES.md), "What one job hands to the next").

### 24. Active Directory health (daily)

No workflow needed: a schedule on the `Active Directory health report` template, every day at 06:30
in your time zone, with `ad_report_hours: 24` (the default) so each change is in exactly one report
([ACTIVE_DIRECTORY.md](ACTIVE_DIRECTORY.md)). With `ad_report_fail: true` the job turns **red** when it finds a problem: put a notification on the template (its **Notifications** tab: on failure) to hear about it. The *ServiceNow tickets* job does not take this report's results - it only works after the checks that hand it findings ([JOB_TEMPLATES.md](JOB_TEMPLATES.md), "What one job hands to the next").

### 52. Auditd tuning, with an approval

```workflow
[Linux - auditd tuning - check]
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: auditd_tuning_workflow_plan
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Linux - auditd tuning]
```

| Step | Template | Link |
|---|---|---|
| 1 | Linux - auditd tuning - check (`auditd_tuning_workflow: true`) | (start) |
| 2 | Workflow gate - has a plan: this step's Variables `workflow_gate_var: auditd_tuning_workflow_plan` | **Run on fail**, from 1 |
| 3 | *Approval*: `Make the audit changes the check listed? (No reboot.)`, **Timeout** 8 hours | **Run on success**, from 2 |
| 4 | Linux - auditd tuning (the same playbook, `auditd_tuning_workflow` not set) | **Run on success**, from 3 |

Both templates are `playbooks/auditd_tuning.yml` with the *Machine* credential (sudo); tick **Prompt on launch** for
**Limit**, and limit it to your container hosts. The check hands each host's changes on (`auditd_tuning_workflow_plan`)
and fails on purpose, `NEEDS APPROVAL`; nothing to change, it stays green. Approve, and step 4 makes each host's lines.
The `containers` line (`auditd_container_exclude`) needs your ISSO's approval before you approve it here. Nothing is
rebooted ([RUNBOOKS.md](RUNBOOKS.md#auditd-tuning-playbooksauditd_tuningyml)).

### 28. VM outage watch (every 5 to 15 minutes)

```workflow
[VM - outage watch]
   |  Run always
   v
[ServiceNow tickets]
```

*Run always*, so a clean run reaches the tickets job too and the incident of a condition that cleared
is noted (or resolved). **Concurrent jobs** off on the workflow, and `vm_watch_window_minutes` set to
the schedule's interval. Click by click: [VM_OUTAGE_WATCH.md](VM_OUTAGE_WATCH.md), "Set it up".

## Horizon workflows

The Horizon templates run on the AAP side against a Connection Server: no Limit, the "Horizon API"
credential ([HORIZON.md](HORIZON.md)).

### 30. Fix broken desktops, with an approval

```workflow
[Horizon - desktops check]  horizon_desktops_mode: approval
   |  Run on fail
   v
[Workflow gate - has a plan]  workflow_gate_var: horizon_desktops_fix
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Horizon - fix the approved desktops]
```

The check fails on purpose when there is a desktop to fix (`NEEDS APPROVAL: ...`), and hands the
list on. The fix job reads each desktop again and fixes only the approved ones still broken. Click by
click, and a rehearsal as Check: [HORIZON.md](HORIZON.md). **Schedule:** e.g. every hour in working hours.

### 31. Push a new golden image, with an approval

```workflow
[Horizon - image push plan]
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Horizon - push the approved image]
```

A survey on the workflow (the pools, the golden image VM, its snapshot, the start, the log-off
policy). A plan with a problem fails and never reaches the approval ([HORIZON.md](HORIZON.md)).

### 41. ESXi host maintenance, with an approval

```workflow
[Horizon - host maintenance plan]
   |  Run on success
   v
[Approval]
   |  Run on success
   v
[Horizon - host maintenance start]
   |  Run on success
   v
[Approval]  "Is the host back?" (no timeout)
   |  Run on success
   v
[Horizon - host maintenance end]
```

A survey on the workflow (the host, the message). After the start, put the host into maintenance in vCenter; when it
is back, approve *Is the host back?*, and *Horizon - host maintenance end* brings out the desktops the start job put
in maintenance mode ([HORIZON.md](HORIZON.md#workflow-esxi-host-maintenance)).

### 32. Horizon reports and the session cleanup

No workflow needed: schedules on `Horizon - health report` (every day 06:00), `Horizon - events
report` (every day 06:10), `Horizon - capacity report` (every Monday 07:00), `Horizon - settings
report` (every Monday 07:10, once its baseline is set), `Horizon - sessions report` (every day
07:30), `Horizon - logon times report` (every day 10:00), `Horizon - FSLogix profiles report` (every Monday 07:20), `Horizon - internal VMs report` (every Monday 07:30) and `Horizon - session cleanup` (every
night 02:00, after a first run as Check).

## Schedules

**What.** A schedule launches a template or workflow at set times. *AAP - set up job templates* makes the workflows,
never their schedules: add them as below.

**How.** Open the workflow (or template) → **Schedules** tab → **Create schedule**:

1. **Name**, **Start date/time**, **Time zone** (use your site's, not UTC, so "06:00" means 06:00).
2. **Repeat frequency** and its details: *Day* (every 1 day), *Week* (on Monday), *Month*
   (on the second Wednesday)...
3. **Prompts**: the survey answers, the Limit and the Job type **for this schedule**. Without
   them, the schedule uses the template's **defaults**. A schedule can only change what the
   template **prompts on launch** or asks in its survey.
4. **Finish**. The schedule's page shows the next run times. Check them once.

| What | When | Launches |
|---|---|---|
| Daily health (or *Everything, every morning*) | every day 06:00 | workflow 1 (or 17) |
| Certificate watch | every day 06:30 | workflow 7 |
| Database watch | hourly | workflow 8 |
| ServiceNow health | hourly | template *ServiceNow health*, with an email **notification on failure** |
| ServiceNow - availability | every 5 to 15 minutes (**Concurrent jobs** off) | template *ServiceNow - availability*, with an email **notification on failure** |
| STIG Manager - availability | every 5 to 15 minutes (**Concurrent jobs** off) | workflow 43 |
| STIG Manager - health | every day 06:15 | template *STIG Manager - health* |
| ServiceNow - weekly activity report | weekly: Friday 15:00 (the last 7 days), or Monday 07:00 with `servicenow_war_period: last-week` | template *ServiceNow - weekly activity report* ([SERVICENOW_WAR.md](SERVICENOW_WAR.md)) |
| ServiceNow - ticket insights | monthly: the 1st, 02:00 (the last 6 months), or quarterly with `servicenow_insights_months: 3` | template *ServiceNow - ticket insights* ([SERVICENOW_INSIGHTS.md](SERVICENOW_INSIGHTS.md)) |
| Weekly compliance | Monday 07:00 | workflow 2 |
| Security posture | Wednesday 07:00 | workflow 6 |
| Patch preview | the Monday before patch night | template *Patch hosts*, **Prompts → Job type `Check`** |
| Patch with checks | monthly, in your window | workflow 3 or 4 |
| Disk space (and the tmp cleanup) | 06:30 daily | workflow 42 |
| Service watch | every 15 minutes (with **Enable concurrent jobs** switched off on the workflow) | workflow *Service watch - approve or self-heal* |
| Windows daily health / weekly compliance | 06:15 daily / Monday 07:15 | workflows 12 and 13 |
| Windows patch | monthly, in the ConfigMgr maintenance window | workflow 14 |
| VMware daily checks (health, alarms, ACT analysis) | every day 06:00 | workflow 18 |
| Active Directory health | every day 06:30 | template *Active Directory health report* (24) |
| vCenter and ESXi certificates | Monday 07:00 | template *VMware - certificate renewal* (25) |
| vCenter and ESXi certificate install | on demand (its survey: the RITM); daily 07:30 with `vmware_cert_install_search: true` | workflow 39 |
| Pick lists (the surveys of workflows 26 and 27) | every 30 minutes | template *VM - refresh the pick lists* |
| Snapshot cleanup | Monday 07:00 | workflow 19 ([VMWARE.md](VMWARE.md), "Snapshots") |
| ESXi security settings | every day 00:00 | template *ESXi - security settings* (20) |
| NetApp ONTAP health | every day 06:00 | template *NetApp ONTAP health report* (21) |
| NetApp volume list (the survey of *NetApp - expand a volume*) | every 30 minutes | template *NetApp - refresh volume list* ([NETAPP.md](NETAPP.md#expand-a-volume)) |
| vSphere capacity planning / VMs created | Monday 07:00 / Friday 12:00 | templates (22, 23) |
| Certificate install | every day 07:00 | workflow 29 |
| DoD PKI bundle check (the CA bundle the certificate installs complete a chain from) | Monday 06:00 | template *PKI - DoD bundle check* ([CERT_INSTALL.md](CERT_INSTALL.md#keeping-the-ca-bundle-current)) |
| fapolicyd | every day 07:00 | workflow 36 |
| STIG drift | weekly, e.g. Sunday 02:00, and after patch night | workflow 33 |
| STIG Manager updated from the recheck | on demand, or after patch night | workflow 37 |
| Checklists imported into STIG Manager | on demand, after new checklists are on the share | workflow 40 |
| Network performance | hourly (**Concurrent jobs** off) | workflow 34 |
| Horizon: broken desktops / reports | hourly in working hours / daily | workflows 30 and 32 |
| VM outage watch | every 5 to 15 minutes (**Concurrent jobs** off) | workflow 28 |
| SolarWinds snapshot (for the reports) | every 10 minutes (**Concurrent jobs** off) | template *SolarWinds - snapshot* ([REPORT_DATABASE.md](REPORT_DATABASE.md#the-solarwinds-snapshot-1960)) |
| Report website - copy | every 15 minutes | template *Report website - copy* ([WEB_REPORTS.md](WEB_REPORTS.md)) |
| VM deploy tickets | every 15 minutes | template *VM - pick up deploy tickets* ([VM_DEPLOY_GUIDE.md](VM_DEPLOY_GUIDE.md)) |
| Network config backup | every day | template *Network config backup* ([NETWORK_CONFIG.md](NETWORK_CONFIG.md)) |

**Notifications** (optional). **Automation Execution → Administration → Notifiers → Create
notifier** (type *Email*, your mail relay). Then on a template or workflow → **Notifications** tab
→ switch on **Failure**. Use it where a ticket cannot help. ServiceNow health is the main case:
if ServiceNow is down, it cannot take a ticket about itself.

## Things that trip people up

- **Red is not broken.** A check job with findings is red by design. Read `Report | result for
  this host`: findings mean the playbook worked.
- **Save the visualizer.** Closing without **Save** loses the graph.
- **A workflow the job made, changed in the visualizer** (a step set to Check to rehearse it) is listed as *CHANGED BY
  HAND* by *AAP - set up job templates*, and left as it is. Set it back, or run the job with
  `aap_templates_overwrite: true` to make it as the catalog has it.
- **One tickets box per check box.** Artifacts from two parents overwrite each other.
- **A step can only be set to Check** (or given a Limit, or survey answers) if its template has
  **Prompt on launch** for it, or a survey.
- **Schedules use survey defaults** unless the schedule sets its own answers (Prompts step).
- **Approvals need a timeout.** Otherwise a forgotten approval keeps the workflow open forever.
  After the timeout it counts as denied.
- **Workflow variables override node answers.** Leave the workflow's **Variables** empty, and
  set answers on each step.
- **Leave the workflow's Inventory empty** unless every step should use it: it only reaches steps
  whose template prompts for the inventory, and a Linux inventory on a Windows step matches no host.
- **Limit on the workflow** applies to every step whose template prompts for a Limit. The
  controller-side templates (ServiceNow tickets, ServiceNow health, POA&M status) must **not**
  prompt for one, or a workflow Limit makes them match no host and silently do nothing.
- **A tickets step fails when nothing reached it.** If the check step died before checking any
  host (credential, project sync, execution environment), the tickets step fails too, so a
  broken schedule shows red instead of green. Read the first red job.
- **No automatic restarts** unless a patch step gets `automatic_restarts` = `yes`.
