# Adding ACT (GenAI) to the runbooks - later, one step at a time

The runbooks work without ACT. Add it when the checks are running well and you want the next
step done for you: **why** it broke and **what** fixes it. This page shows how the runbooks and
ACT fit together, how to turn it on per template, and how to write your own check so it works
with ACT automatically.

## How they fit: checks find WHAT, ACT finds WHY

<!-- figure:act_modular -->

```text
check roles (deterministic, cheap)
  disk, services, selinux, mariadb ...
  each finding: summary + hint command
     |
     v
site_act (the bridge)
  the findings, one line each, + the hint commands' output
  + your level (explain / diagnose / self-heal)
     |
     v
ACT (GenAI)
  root cause, evidence, the exact fix
  (runs it, or proposes it, as the level says)
```

- The **checks** decide *whether* something is wrong. They are plain Ansible: the same answer
  every time, and they are free. The model is only called for hosts with findings.
- Every finding carries a **hint**: the read-only command a person would run next. ACT gets
  those commands' output as evidence. A new check you write is therefore usable by ACT with no
  extra work.
- **`roles/site_act`** is the only place that talks to ACT. Every runbook uses it the same way.
  Turning ACT on is a variable, not a code change.
- Host names, IP addresses and user names are **pseudonymized** before anything reaches the
  model (ACT 0.6.18 and newer). Its replies are translated back on the host.

## The three levels

| Level | ACT does | Changes to hosts | Approval step? |
|---|---|---|---|
| `explain` | reads the evidence (the hint commands' output, collected by Ansible) and writes the root cause and a suggested fix. **It runs no commands itself** | none | no |
| `diagnose` | investigates by running **read-only** commands itself, then proposes exact fix commands. Every change is refused and waits for a person | only after approval | yes: the job fails with `NEEDS APPROVAL` → approval step → *Apply approved ACT fix* |
| `self-heal` | like `diagnose`, but may **run fixes that match `site_act_allow`** by itself (for example `systemctl restart chronyd`). Anything else still waits for approval. The checks then run again to prove the fix worked | only fixes you listed | only for the other fixes |

Start with `explain`. Move a runbook to `diagnose` when ACT's explanations have been right for a
while. Use `self-heal` only for fixes you would let a junior admin do unasked: start a stopped
service, restart a hung one.

**Never fixed automatically, at any level:** hosts in `site_act_diagnose_only_groups` (default:
`aap`, `aap_hosts`, `sat`, `idm`, `netapp`, `netapp_console_hosts`; `aap` and `aap_hosts` are always
kept, whatever list you write). There `self-heal` becomes `diagnose`, and the apply step skips
them: it prints the approved command for a person to run by hand.

## Sites without GenAI

Set `site_act_enabled: false` in `playbooks/group_vars/all.yml`. Run **AAP - set up job templates** and
**Site portal - deploy**. Readiness needs no model key or endpoint. Demands still syncs, with ACT reviews,
triage and Ask actions hidden. To enable ACT later, set `site_act_enabled: true`, configure the endpoint and
map the **ACT model key** credential. Rerun **AAP - set up job templates** with `aap_templates_match: [credentials]`
and **Site portal - deploy**. See [Enclaves](ENCLAVES.md#sites-without-genai) for optional services.

## Turn it on

### 1. The ACT model key credential

Create the credential type `ACT model key` (`aap/credential_types/act_model_key.yml`) and one
credential with your key: the GenAI key for GenAI.mil, or the AskSage key for Ask Sage
([SETUP_AAP.md](SETUP_AAP.md), steps 2-3). For the GenAI beta proxy, also create
`ACT GenAI beta key` (`act_genai_beta_key.yml`). Attach the credential(s) to the **Health check**
and **Troubleshoot** templates (and *Service watch - check*), next to `Linux ssh (sudo)`. This is
the only place a key lives. The apply steps do not call the model: they run the approved commands
themselves, so they need no key.

### 2. Pick the model provider

ACT can talk to three providers. Pick one with **`site_act_provider`**. **GenAI.mil (`genai`) is the default
and the one to use: Ask Sage is retired for now.** Its settings stay below, unused, in case it comes back.

| `site_act_provider` | Provider | Key (credential) | Also set |
|---|---|---|---|
| `genai` (default) | GenAI.mil | *ACT model key*, **GenAI API key** field | nothing (optional: `site_act_model`) |
| `asksage` | Ask Sage (**retired for now**: do not pick it) | *ACT model key*, **AskSage API key** field | `site_act_url`: your organization's Ask Sage API URL. The default is `https://api.genai.army.mil/server/openai/v1/chat/completions` |
| `genai-beta` | GenAI.mil beta proxy (preview models) | *ACT GenAI beta key* (`aap/credential_types/act_genai_beta_key.yml`) | nothing |

The settings:

| Setting | What | Default |
|---|---|---|
| `site_act_provider` | `genai`, `asksage` or `genai-beta` | `genai` |
| `site_act_models` | the model **for each provider**, so the model follows the provider you pick, e.g. `{genai: gemini-4-argon-withtools, asksage: gpt-5.6-sol-gov}` | ACT's default for the provider |
| `site_act_urls` | the API URL for each provider, e.g. `{asksage: https://<host>/server/openai/v1/chat/completions}` | ACT's default for the provider |
| `site_act_model`, `site_act_url` | one model / URL for this run, whatever the provider (a survey answer) | empty: use the two above |
| `site_act_worker_models`, `site_act_worker_model` | optional worker model tier for the per-item first pass (per provider, or one for this run); the smart model settles what it cannot and writes the verdict ([Model tiers](#model-tiers-a-worker-model-for-the-bulk-the-smart-model-for-judgement-11370)) | empty (smart model only) |
| `site_act_ca` | a CA bundle file **on the hosts**, if the provider's certificate comes from a CA the hosts do not trust yet (for example a DoD CA not in `/etc/pki/ca-trust`) | the host's normal trust store |

**Where to set them:**

- **For everyone**: `playbooks/group_vars/all.yml` in this project (the file has these lines ready
  as comments). A setting there beats the *inventory's* Variables box in AAP, so put it in one of
  the two places, not both. Which place wins in every case: [VARIABLES.md](VARIABLES.md).
  ```yaml
  site_act_provider: genai                 # the default provider
  site_act_models:                         # the model follows the provider you pick
    genai: gemini-4-argon-withtools
    asksage: gpt-5.6-sol-gov
  site_act_urls:                           # only if your Ask Sage is not ACT's default URL
    asksage: https://<your ask sage host>/server/openai/v1/chat/completions
  ```
  (Ask Sage is retired for now: keep `site_act_provider: genai`.)
- **For one group**: the group's settings file (`playbooks/group_vars/<group>.yml`), or the
  group's **Variables** box in AAP. For example `site_act_provider: asksage` there, and only that
  group's hosts use Ask Sage (with its model from `site_act_models`).
- **For one template**: its **Variables** box (*Extra variables*), for example
  `site_act_provider: asksage`. It beats everything above, for every run of that template.
- **Per launch**: the survey questions in step 3 (a survey answer beats everything too).

The API **key** is never a variable: it comes from the *ACT model key* credential on the template.

These settings apply to every runbook that uses ACT, including *Service watch* and *Apply approved
ACT fix*. If the key for the chosen provider is missing, ACT does not run: the job says
`ACT did not run: this job has no API key for provider asksage. Attach ...`, and the findings
are still reported.

**Network:** ACT runs **on each host**, not in AAP. So each host must be able to reach the
provider's URL over HTTPS. If they go through a proxy, add it:
`site_act_env: {HTTPS_PROXY: "http://proxy.yoursite.mil:8080"}`.

**Models served only on `/v1/messages`** (ACT 0.6.19 and newer). Some gateways offer a model
only through the Anthropic endpoint and answer HTTP 400 for it on `.../v1/chat/completions`. ACT
tries the other endpoint by itself, with nothing to set. To test your models and set the
switches on purpose, follow [Both endpoint formats and `:probe`](#both-endpoint-formats-and-probe-act-0619-and-newer) below.

**How long ACT may take.** `site_act_model_timeout` (default **600** seconds) is the time the model
may take for one answer, retries after a provider error included (ACT's `GENAI_TIMEOUT`; ACT's own
default, 90, is too short for a long analysis or a busy provider). `site_act_timeout` (default
**1200**) is the whole ACT run, several answers. They apply to every ACT job: the runbooks with
`use_act`, the VMware alarms and capacity analyses, *Service watch*. A
`model turn exceeded the 600s total timeout after a transient provider failure` means the provider
was failing and retrying for that long: run it again; if it repeats, raise both in `all.yml`
(`site_act_model_timeout: 900`, `site_act_timeout: 1800`).

**Streaming.** Every ACT job has the model stream its answer (`ACT_STREAM=1`): data keeps flowing
while it writes, so a firewall or proxy that cuts quiet connections (`network error reaching API:
connection reset by peer`, often on the longer answers only) no longer does. Where a gateway cannot
stream, ACT notices and sends normal requests by itself. To turn it off:
`site_act_env: {ACT_STREAM: "0"}`.

**A plain answer when ACT only reads (0.44.5).** When a job only asks ACT a question - the evidence mode of the WAR,
the VMware alarms, capacity planning, log analysis, right-sizing, VM - ask a question, the VM deploy's GenAI proposal
and the `explain` level - ACT gets `ACT_TOOLS=0`, `ACT_JSON_MODE=0` and `ACT_PREFILL=0`: the model is offered none of
ACT's own steps (tools, the action schema, a `{` to go on from) and answers in plain text. With them it could only
answer as a step - `{'action': 'plan', ...}` or `{'message': ...}` instead of the answer. `site_act_env` wins over
them. ACT's loop (`diagnose`, `self-heal`) keeps its tools.

**Model tiers and `ACT_DELEGATE`.** Set `site_act_worker_model` (or `site_act_worker_models`) so the worker model tier
does the per-item first pass while the smart model settles what it cannot and writes the verdict
([Model tiers](#model-tiers-a-worker-model-for-the-bulk-the-smart-model-for-judgement-11370)). Jobs start ACT with
`ACT_DELEGATE=0` unless `site_act_env` says otherwise.

**"ACT gave no analysis: the model answered as a chat".** Now and then a model loses the thread and
answers like a chat window ("I am ready. What task or command would you like me to assist you
with?") instead of analysing the findings; whatever it tried to run then is no fix. The report says
so (ACT status `no_analysis`) and nothing is passed on for approval. Run the job again; if it
repeats with one model, switch that template to another (`site_act_models`).

Anything else ACT should know about your site goes in the same places (for example `playbooks/group_vars/all.yml`):

```yaml
site_act_extra_instructions: >-
  RHEL 9 servers under DISA STIG. fapolicyd and SELinux are enforcing. Never suggest disabling them.
```

**All settings**, with their defaults: [site_act](VARIABLES_REFERENCE.md#site_act).

### 3. Survey questions

On **Health check** and **Troubleshoot** → **Survey** → **Create survey question**:

| Question | Variable | Type | Choices | Default |
|---|---|---|---|---|
| Ask ACT (GenAI) about the findings? | `use_act` | Multiple Choice (single select) | `no`, `yes` | `no` |
| What may ACT do? | `site_act_level` | Multiple Choice (single select) | `explain`, `diagnose`, `self-heal` | `explain` |
| Which model provider? (optional) | `site_act_provider` | Multiple Choice (single select) | `genai`, `genai-beta` (leave `asksage` out while Ask Sage is retired) | the one in your settings |
| Which model? (optional, blank = the provider's model from `site_act_models`) | `site_act_model` | Text, not required | | blank |

Leave out the last two if everyone uses the same provider. Your setting (section 2) then applies.

### 4. Try `explain` by hand

Launch **Troubleshoot** on a host with a known problem: `ts_area` = `service`, `ts_service` = the
unit, `use_act` = `yes`, `site_act_level` = `explain`. In the output, read **`ACT | what ACT
says`**. With ACT on, the host's ServiceNow ticket includes this analysis too.

### 5. `diagnose` with the approval workflow

*AAP - set up job templates* makes *Fix with approval (ACT)* (1.107.0), and adds the survey questions of step 3
(`use_act`, `site_act_level`) to *Health check* and *Troubleshoot* when they are missing ([WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#5-fix-with-approval-act)).
What happens:

1. The health check finds, for example, `required service chronyd.service is inactive`.
2. ACT (`diagnose`) looks at the unit, its log and the config, and proposes `systemctl start
   chronyd`. The command is refused, so the job fails: `NEEDS APPROVAL - ... ACT proposes:
   systemctl start chronyd`.
3. The workflow stops at the approval step. The approver reads ACT's report and approves.
4. **Apply approved ACT fix** runs **exactly** `systemctl start chronyd` itself: no model and no
   key, so nothing can be reworded between the approval and the fix. A last check refuses a few
   commands even after approval (reboot, `mkfs`, `usermod` ...; see
   [APPROVED_COMMANDS.md](APPROVED_COMMANDS.md)).
5. The same checks run again, without ACT, and the job is green only if the problem is gone. The
   tickets step notes the ticket as cleared.

### 6. `self-heal` for the fixes you trust

```yaml
# playbooks/group_vars/all.yml  (or the settings file of one group)
site_act_allow:
  - 'systemctl (start|restart) (chronyd|rsyslog|crond)'
```

Each entry is a regular expression that must match the **whole** command. Keep them narrow: name
the services, never `.*`. Then pick `site_act_level` = `self-heal`. After ACT applies an allowed
fix, the checks with findings run again. The report shows `cleared: ...` or `still there: ...`
and reflects the state **after** the fix.

## Both endpoint formats and `:probe` (ACT 0.6.19 and newer)

**What this is for.** A model gateway can offer a model on two web addresses: the *OpenAI* one
(the provider URL, ending in `/v1/chat/completions`) and the *Anthropic* one (ending in
`/v1/messages`). Some models answer on only one of them. If ACT prints
`HTTP 400 ... bad request` for a model that the gateway lists, this is the usual cause. ACT can now
speak both, and `:probe` tests which one each model needs.

**Two facts that shape the steps:**

- `:probe` is a command you type at the ACT prompt. **It cannot run inside an AAP job** (jobs
  are not interactive). So you run it **once, by hand, on one lab host**, and then put the result
  into settings the jobs read.
- In a job, ACT already works out the format by itself (one refused request, then it switches),
  so the jobs may need no change at all. The settings below only save that one wasted request per
  run, or point at an Anthropic address that is not the default.

**Not verified against a real gateway.** These steps were written from ACT's own documentation and
tests. Nobody has run them against your gateway yet; treat the first run as the test.

### Step 1: check which ACT the project carries

`vendor/act/VERSION` must say `0.6.19` or newer. This release carries **0.7.4**. It sends the key
only to an `https://` provider URL (an `http://` URL is refused unless
`site_act_env: {ACT_ALLOW_HTTP: "1"}`), and more dangerous commands always need a person (see
[APPROVED_COMMANDS.md](APPROVED_COMMANDS.md)). New in 0.6.22 and 0.6.23, all automatic:

- **A bigger output limit for thinking models (0.6.23).** Gemini 2.5 and later, GPT-5 and the o-series
  think before they answer, and the thinking counts against the output limit. At ACT's old limit
  (4096 tokens) the thinking could use it all and the answer came back **empty** - on GenAI.mil every
  Gemini model did that in `:probe`. These models now get 16384 (others keep 4096). It is a ceiling,
  not a charge: you pay for the tokens used. To force one value: `site_act_env: {ACT_MAX_TOKENS: "8000"}`.

- **Temperature per model.** Gemini 3 models (and GPT-5 / o-series reasoning models) get **no**
  temperature, so they use their own default (1.0): Google's Gemini 3 developer guide says to keep
  it at 1.0 and that lower values can make the model loop. Other models keep 0.2. To force a value
  for every model: `site_act_env: {ACT_TEMPERATURE: "0.2"}`.
- **Fewer empty answers.** A reply cut off at the output limit (the model's thinking used it all)
  is asked again once with a higher limit; an empty reply is asked again once with a strict JSON
  schema of ACT's actions; a reply the gateway's content filter blocked is reported as that.
- **Structured output.** When a model refuses ACT's function-calling format, ACT asks for a strict
  JSON schema instead of "any JSON object", so the gateway itself guarantees a valid answer.
- **HTTP 429 (too many requests):** ACT waits as long as the gateway asks (`Retry-After`). A spent
  credit quota still stops the run (it would not help to wait).
- **Clearer errors.** A model alias the gateway retired (GenAI.mil retires aliases 60 days after
  deprecation) is reported as that, not as a missing endpoint or a permission problem; a locked or
  wrong key says to enter a new one.
- **Interactive only:** replies stream in (a counter shows progress) and **Esc** cancels a reply
  that is still coming. Jobs do not stream (nothing to watch, and some proxies break streaming).
- **Tool-result turns** (command results sent back the way function-calling models expect): only
  for models `:probe` confirmed - see step 5. If it is older, update it first: README section
"Updating ACT" (`scripts/update-act.sh`).

### Step 2: put ACT on one lab Linux host

Any host that can reach the gateway will do; it does not have to be one of your managed hosts. Copy
the file `vendor/act/act` there (WinSCP, or `scp` in PowerShell), then on the host:

```bash
chmod 700 act
```

### Step 3: give it your key without writing the key anywhere

Type this on the host. It asks for the key without showing it, and keeps it only in that terminal
session (use `GENAI_BETA_KEY` or `ASKSAGE_KEY` for the other providers):

```bash
read -rs GENAI_KEY; export GENAI_KEY
```

Paste the key, press Enter, and do not `echo` it. If the provider URL is not ACT's default, also
`export GENAI_URL='https://<your gateway>/v1/chat/completions'`.

### Step 4: run `:probe`

```bash
./act
```

At the ACT prompt:

```
:probe all
```

`:probe all` tries every model the key lists, on both endpoints, with a small request and then
ACT's full request. For each it shows what worked and, for a refusal, **the gateway's own reason**.
`:probe <model name>` tests just one; `:probe model1 model2` (spaces or commas) tests several.
Write down, for each model, which endpoint worked (`openai` or `anthropic`). Leave ACT with an empty
line (or Ctrl-D). From 0.6.23 `full OK` means the model gave a usable answer; `full empty (...)` or
`full no action (...)` says what came back instead (for example `finish_reason=length`: the model ran
out of output room), and a test that needed more room says `OK (needed a higher output limit: N)` -
ACT remembers that limit for the model.

From 0.6.22 each model also gets these lines (under its `basic` / `full` lines):

| Line | Meaning | What to do |
|---|---|---|
| `stream OK` / `stream not supported (...)` | whether replies can stream in (interactive use only) | nothing |
| `structured output OK (strict)` / `OK (non-strict)` / `not supported (...)` | whether the gateway enforces ACT's JSON schema for this model | nothing: ACT uses the best one that works |
| `tool results OK` / `tool results not supported (...)` | whether this model accepts command results as tool turns | **write it down**: step 5 |
| `temperature: model default` / `temperature: 0.2` | what ACT sends | nothing (to force a value: `ACT_TEMPERATURE`) |
| `output limit 16384 (thinking model)` / `output limit 4096` | the most the model may write per answer, thinking included (0.6.23) | nothing |
| `full empty (finish_reason=length ...)` | even the higher limit was not enough for that test | tell the maintainer; or `ACT_MAX_TOKENS` higher |

The result is remembered for the session. If a setup file already exists for your user on that host
(`~/.config/act/config.json`), ACT also saves the format there (only the format table, never the
key).

**Windows.** ACT for Windows (`vendor/act-windows/act.ps1`) has the same `:probe` command. Run it
the same way on a lab Windows host, in PowerShell, and enter the key with `:setup`. Its result
goes into the Windows jobs' settings as above. (Not run by hand for this page.)

### Step 5: tell the jobs

A job does not read the lab host's file (it runs as another account, on another host), so put the
result in settings, in the same places as the other ACT settings (section 2):

| Your probe result | Setting in `playbooks/group_vars/all.yml` (or a group file) |
|---|---|
| All the models you use work on the OpenAI endpoint | nothing to set |
| Some models work only on the Anthropic endpoint | nothing to set (ACT learns it during the run); optional, to skip the one refused request per run when **every** model you use is Anthropic-only: `site_act_env: {ACT_API_FORMAT: anthropic}` |
| The Anthropic endpoint is at a different address than the OpenAI one with `/messages` in place of `/chat/completions` | `site_act_env: {GENAI_ANTHROPIC_URL: "https://<host>/.../v1/messages"}` (`ASKSAGE_ANTHROPIC_URL` or `GENAI_BETA_ANTHROPIC_URL` for the other providers) |
| A model you want is listed for the key but works on neither | it is not available to your key; ask the gateway's owner. Choose another model in `site_act_models` |
| `tool results OK` for the model your jobs use (0.6.22) | optional: `site_act_env: {ACT_TOOL_RESULTS: tool}`. Jobs then send command results as tool turns, which function-calling models handle best on long runs. If a model refuses them anyway, ACT switches that model back by itself |
| `tool results not supported` | nothing to set (the default sends results as ordinary messages, as before) |

`ACT_API_FORMAT: anthropic` applies to **every** model ACT uses in the job. If you use both kinds,
leave it out.

### Many hosts at once: `site_act_concurrency`

Every host in one job uses the same key, and GenAI.mil's default quota is **60 requests and 200,000
tokens a minute** per key (and a daily credit budget). A Health check with `use_act` on 20 hosts with
findings would otherwise run ACT on as many hosts at once as the job's forks allow, and the gateway
answers HTTP 429. `site_act_concurrency` (default **3**) caps how many hosts run ACT at the same
time; the rest wait their turn. `0` = no cap. ACT itself also waits when the gateway sends a 429
with `Retry-After`.

### Hosts with the same findings: `site_act_group`

Many hosts of one job often found the same things: the same service down, the same disk nearly full. At the
`explain` level, ACT reads the first host of each such group only. The others take its answer.

- Each host's report says so: *The same findings on 4 hosts: web01, web02, web03, web04 (ACT read web01; the
  others take its answer).*
- Findings count as the same without their numbers, times, addresses and the host's own names. *91% full* on
  one host and *95% full* on another is the same finding. Ports, quoted names (a unit, a mount), the finding's id
  and its read-only hint stay: port 443 and port 636, or unit *postgresql* and unit *nginx*, are not.
- Hosts are grouped within one batch of the play (`serial`), and each pass of a play groups on its own findings.
- When the first host's ACT fails, the others say why; they do not show it as a shared answer.
- `diagnose` and `self-heal` always ask each host: a fix is for the host it was found on.
- A job that brings its own evidence for each host (troubleshoot) asks each host.
- fapolicyd's analysis groups the same way: the same blocks (what, by which program, how) and the same findings
  (a trust file that cannot be read ...) on several hosts are read once, however often each was blocked.
- `site_act_group: false` asks every host.

### Many items at once: `site_act_batch`

The jobs where ACT reads evidence - the VMware alarms analysis, capacity planning and log analysis - ask
ACT about **5 items per question** (`site_act_batch`): 15 alarms are three questions of 5, each with
only its items' evidence, and the answers make one report. One long answer about many items is what a
gateway or proxy cuts off (`the reply was cut off`), or what runs past `site_act_model_timeout`. When one
question fails, the others' analyses are still in the report and the job names the items that were not
analyzed (`P6-P10 not analyzed: ...`). `site_act_batch: 3` for a slow model or a strict gateway; `0` asks
everything in one question. Each job has its own setting too: `vm_alarm_act_batch`, `vm_capacity_act_batch`,
`log_analysis_act_batch`.

### How the jobs on the AAP side ask ACT

The jobs where ACT reads evidence on the AAP side ask through one engine (`plugins/action/site_act_ask.py`).
These are the log analysis, the VMware alarms, capacity and right-sizing analyses, the WAR, ticket insights,
the incident documents, the triage of a finding, VM ask and deploy, the outage review and the STIG answer keys.
One job asks like this:

- One check of the way to the model, for all its questions. When the model cannot be reached, the report says
  so once, and nothing is asked.
- One copy of ACT for the whole job, in a private temporary folder that is removed after.
- Its questions run `site_act_concurrency` (3) at a time, or up to 4 when it is `0`. They come back in the
  order they were asked.
- A question that failed is asked once more (`site_act_retries`, default **1**; `0` = never again). In the
  jobs that ask in batches, an answer the job cannot read is asked again too. All tries of one question share
  its time (`site_act_timeout`, or the job's own cap): a question that ran out of it is not asked again. An
  answer that came is kept when the next try fails.
- A question with no evidence is never sent. The report says *No evidence to read: ACT was not asked.* The
  evidence is checked as it is sent, cut at `act_triage_evidence_total_chars` (1,500,000 characters).
- What ACT reads always starts with one fixed line, so ACT only reads and answers. It never works on its own
  or runs a command on the AAP node.
- ACT masks the host names, as before (`act_triage_pseudonymize`, default `true`).
- The check of the way uses ACT's own environment: the job's proxy and `NO_PROXY` settings. A proxy with a user
  name and password (`user:pass@`) is not checked; ACT is asked and says itself when it fails.
- ACT starts through the same launcher as every ACT run (`act_launch.py` of the `act_triage` role, 1.104.0). ACT
  gets only an allowlist of the job's environment, never its other credentials (`VMWARE_PASSWORD`,
  `SN_PASSWORD` ...). The keys and `site_act_env` go on the launcher's input, never on a command line. A name in
  `site_act_env` that ACT may not get stops the job's questions before any is asked; the report names it, never
  its value. `site_act_env` cannot turn the masking off.
- With a model time of the job's own (the outage review's `vm_outage_act_model_timeout`), each ACT run is held
  to twice it and a minute, `site_act_timeout` at most.
- A question that could not be asked at all gets its own reason. The others keep their answers.
- ACT's answer is never printed in the job's output. The report shows what it needs.
- With the **Report database** credential on the template, the batched jobs keep their answers (1.136.0,
  `site_act_cache`). A later run with the same question takes the kept answer, and ACT is not asked. Its report
  says *N of M answer(s) from an earlier run*. See [REPORT_DATABASE.md](REPORT_DATABASE.md), *ACT's answer cache*.

The STIG answer keys ask every rule in one call too (`evidence_many.yml`): the drafts, then the cross-check.

### Model tiers: a worker model for the bulk, the smart model for judgement (1.137.0)

Off until you set a worker model. Then the jobs that ask ACT about many items on the AAP side send each item to a
cheaper, faster **worker** model first. The model you already set (`site_act_model`, `site_act_models`) becomes the
**smart** model. It gets only what the worker could not settle, and it writes the report's verdict.

| Job | Worker model (each item) | Smart model |
|---|---|---|
| Log analysis | each batch of patterns | critical patterns at once; the verdict |
| VMware alarms ACT analysis | each batch of problems | critical problems at once; the verdict |
| VMware capacity analysis | each batch of estimates | the verdict |
| VM right-sizing | each batch of suggestions | the verdict |
| STIG answer keys | each rule's draft and each cross-check answer | a draft with no code, an `unsure` verdict |
| WAR, outage review, ticket insights, incident documents, VM ask and deploy, a finding's triage | - | all of it (one judgement each) |
| Health check (`explain`), fapolicyd | - | all of it (ACT runs on each host, not through the engine) |

How it works:

- **The worker answers first.** Its model goes in ACT's own model setting (`GENAI_MODEL` ...). Nothing else changes:
  the same launcher, the same evidence, the keys only on the launcher's input, the masking last. The worker only reads
  the evidence the job collected. It runs no command.
- **An item the job marks critical** (an alarm or a log pattern at level critical) goes to the smart model at once.
- **The smart model checks the worker once.** A question goes to the smart model when the worker:
  - gave no answer;
  - gave an answer the job cannot read, or left an item out;
  - is unsure: a confidence under 50 ("a guess" in the jobs' own prompts), an `unsure` cross-check verdict, or a draft
    with no code;
  - calls an item critical.

  The worker is asked once (`site_act_retries` does not apply to it): the smart model is its second try. The smart
  model gets the same task and evidence, once, in the time the worker left of `site_act_timeout`. Its answer is final,
  even when it is unsure: nothing goes back to the worker or is asked a third time. When the smart model fails, or its
  answer cannot be read, a worker answer that could be read stays, and the report says so.
- **The smart model writes the verdict.** It reads only the short answers: for each item its id, cause, fix and
  confidence, with secrets masked. It never reads the evidence, nor a line an answer quoted from it. Its verdict is the report's
  overall. When it cannot be read, each batch keeps its own lines, and the report says so.
- **One line in the report** says which model answered how many items: *ACT models (site_act_worker_model): 12 item(s)
  answered by the worker model (...), 3 by the smart model (...); 2 re-asked after the worker (1 critical, 1 unsure). The
  overall verdict: the smart model, from the answers.*
- **The answer cache** (`site_act_cache`) keeps each tier's answers under its own model. A worker's answer never
  stands for the smart model's, or the other way round. A run where every answer is kept reaches no model at all.

Example: hydrogen as the worker, carbon or argon as the smart model. Use the model ids your provider gives; a list
of them is in ACT's `:models`.

```yaml
# playbooks/group_vars/all.yml
site_act_models: {genai: <carbon or argon model id>}       # the smart model (argon: gemini-4-argon-withtools)
site_act_worker_models: {genai: <hydrogen model id>}       # the worker model
# site_act_worker_model: <id>                              # or one worker for this run, whatever the provider
```

ACT 0.6.28 has sub-agents of its own (`delegate`, `--worker-model`) for a person at the keyboard. The jobs do not use
them: every job's ACT starts with `ACT_DELEGATE=0` (`site_act_env: {ACT_DELEGATE: "1"}` turns them on). The tiers above
are how a job splits its work between two models.

Each job can turn tiers off and stay on the smart model: `log_analysis_act_tiers`, `vm_alarm_act_tiers`,
`vm_capacity_act_tiers`, `vm_rightsize_act_tiers`, `answer_keys_act_tiers` (all `true`). Without a worker model, or with
the job's switch `false`, every question goes to the smart model, exactly as before 1.137.0. A worker that is the smart
model is one tier too.

What it saves, and what it does not: most items are read by the worker model, which is quicker and lighter on the
gateway's quota. The smart model reads far less: the items the worker could not settle, and one short summary. Both
tiers use the same key, so they share its quota (GenAI.mil's default: 60 requests and 200,000 tokens a minute). A run
makes a few more requests than before: one for the verdict, and one for each item checked again. Watch the report line
for a week. When most items are re-asked, the worker model is too weak for that job: turn tiers off for it.

### Causes: one answer shape for every "why" report

When a report asks ACT why (the log analysis first; the alarms, health check, fapolicyd and right-sizing
analyses after it), ACT answers in one shape, read by `plugins/module_utils/act_causes.py`:

- **causes**: each with a short `key`, a one-line `title`, the `patterns` it explains (each pattern in one
  cause only), the `hosts`, a `confidence` from 0 to 100, at most 5 `evidence` lines, and at most 6
  `steps` - each `do` (in plain words), `cmd` (the exact command, or none) and `why`;
- **noise**: the items that are harmless, with an optional reason each;
- **overall**: what to do first.

What does not fit is mended and said: a cut line, a pattern named twice (the first cause keeps it), a
pattern not asked about. Some things are left out and said instead:
- a confidence outside 0 to 100;
- a command too long to keep whole (a cut command is never offered to copy);
- a cause that names no pattern.

A job that runs ACT's own playbook (`vendor/act`, the fapolicyd denials) cannot ask for that shape. Its answer is text by
labels - BLOCKED, WHY, LEGITIMATE?, FIX, RISK for each finding, the commands in backticks - and `act_causes.from_text` reads
it: a finding that names a denied file becomes a cause (the commands its steps, the risk the last step's reason), and one
that names no file is left out. A host whose answer has such a finding gets no text section; the others keep theirs.

An answer in the older shape (one analysis per item) becomes one cause per item, also beside batches of the
new shape. Answers asked in batches are joined the same way whatever order they come back in. Each pattern's
own record in the job's output follows the joined cause. The report shows the
causes as cards (`site_filters.report_cause_cards`): the order is the data's - the worst level, then the
confidence - never ACT's.

### How to verify

1. **The probe result:** in step 4 every model you plan to use shows one endpoint that worked.
2. **A job:** launch **Troubleshoot** with `use_act` = `yes`, `site_act_level` = `explain`, and the
   model in `site_act_model` (or set through `site_act_models`) on a host with a known finding. In
   the output, task `ACT | what ACT says` holds an analysis, not an `HTTP 400` message.
3. **The old symptom is gone:** search the job output for `400`. A line saying ACT switched to the
   other endpoint is fine; a final `HTTP 400` for the model is not (then the probe said neither
   endpoint works: step 5, last row).

If a step fails, the message after `HTTP 400` is the gateway's reason: copy it exactly when you ask
its owner for help, but remove the key and host names first.

## Old copies of ACT

### Where ACT lives

| File | What it does |
|---|---|
| `vendor/act/act` | The ACT file in the AAP project. This is the copy the job sends. |
| `vendor/act/VERSION` | The version shown in the headline. |
| `vendor/CHECKSUMS` | The expected SHA-256 of the project file. |
| `/opt/act/act` | The copy the jobs use on the server. |
| `/usr/local/bin/act` | The usual command people run. By default the job links an old copy here to `/opt/act/act`. |

To change the version, copy **all three project files together** from one release zip. Sync the project in AAP.
Run *ACT - find and replace old copies* in Check. Read the headline. If it shows the version you want, run it again without Check.

### Install or put back ACT

By default (`site_act_install: false`), *ACT - find and replace old copies* only replaces or links an existing old copy.
To also install or restore missing ACT, set `site_act_install: true` or pick **Yes - install and link it** in the job's
*Install ACT where it is missing?* survey pick list (the default is **No - only replace what is there**).

Two common cases this fixes:

- The `/usr/local/bin/act` link was removed while `/opt/act/act` is still there: the job links `/usr/local/bin/act` to `/opt/act/act`.
- `/opt/act` was removed, leaving a dangling link at `/usr/local/bin/act`: the job installs the project's ACT at `/opt/act/act` (`0755`, root) through the same staged, checksum-verified path as an update.

If both are missing, the job creates both. A new `/opt/act` has mode `0755`. Existing folder modes stay unchanged.
With install enabled, `site_act_old_bin: delete` works like `link`. The job backs up a recognized old ACT and
puts the link in place on the first run. Running it again leaves the link alone.
Only a missing destination qualifies a broken link for repair. Other live links, loops and files without
an `ACT_VERSION` line stay in place.
In Check it changes nothing and says what it would do.
The same guards apply: `python3` 3.6 or newer is needed to create the link, `/usr/local/bin` (the link's parent folder) must already exist as a real folder (never created), and symlinked folders or a directory at `/opt/act/act` are refused with one line.

### Reading the report

| Line in the report | What it means | What to do |
|---|---|---|
| The project carries ACT 0.7.5 | This is the version in the project. | If it is old, refresh the three files above and sync. |
| Check run: nothing was changed | The job only looked. The Check report is separate from the last real run. | Review it before running without Check. |
| ACT 0.7.5 installed in /opt/act | `site_act_install` installed the project copy where `/opt/act/act` was missing. | No action. |
| ACT 0.7.5 would be installed in /opt/act | Check found `/opt/act/act` missing with `site_act_install` on. | Run again without Check. |
| /usr/local/bin/act linked to /opt/act/act | `site_act_install` created or repaired a missing or dangling link. | No action. |
| Updated 0.7.2 -> 0.7.5 | The job put the project copy on the server. | No action. It kept the previous file in `/opt/act/old`. |
| 212 servers are on ACT 0.7.5 | These copies match the project. | Open the group to see the names. |
| Would update | Check found a different file. | Run again without Check. |
| Not installed | `site_act_install` could not install (symlink folder, `/opt/act/act` is a directory, or bad stage). | Follow the reason in the row and run again. |
| Not updated | The setting is `report`, a folder is unsafe or the staged file did not match. | Follow the reason in the row. Use `site_act_old_bin: link` to replace old copies. |
| No ACT on this server | There is no installed file and no copy to link. | Run again with `site_act_install: true` or pick **Yes - install and link it**. |
| /opt/act/act is a link to … (left alone) | The job will not replace that link. | Check its destination. Use a regular file at `/opt/act/act` for automatic updates. |
| Another act at … | Typing `act` may run a different copy. | Add that full path to `site_act_old_bins`. Keep `/usr/local/bin/act` in the list too. |
| Failed | A server step failed. | Check the path, free space and permissions shown in the row. Run again. |
| Not checked | The job could not check that server. | Check the target, connection and AAP machine credential. |
| SA-ACT-01 | The project files failed the check. | Copy all three from the same release zip and sync the project. |
| SA-ACT-02 | Install left a file or link alone. | Check the named path and its destination before retrying. |

The version table counts the installed copies left after the run. In Check it counts the versions still there.
Only this job also looks in `/usr/local/sbin`, `/usr/local/bin`, `/usr/sbin`, `/usr/bin` and the `bin` and
`.local/bin` folders under `/root` and `/home/*` (up to 1,000 homes). It leaves unlisted paths alone.
A link outside the install folder can show `ACT unknown` because the search does not follow it.

### Troubleshooting

#### SA-ACT-01

AAP checks the project before updating any server. Check that `vendor/act/VERSION` has a value and
`vendor/CHECKSUMS` has a line for `vendor/act/act`. Replacing the script alone can leave the old checksum.
Copy all three files together from the release zip, sync the project and run Check again.
Other jobs skip the old-copy step and continue.

#### SA-ACT-02

The path contains something other than a recognized ACT, the link cannot be resolved safely, or a name was
taken during installation. Check the file or link on that server and confirm which program belongs there.
If another job was installing ACT, wait for it to finish and run Check again.

The code also names a path in `site_act_old_bins` that is not written in full: it does not start at `/`, or it
holds `.`, `..`, a doubled slash or a slash at the end. Write the path as it is on the server, for example
`/usr/local/bin/act`.

A line "... is the installed ACT: left as it is" means the install path itself is in `site_act_old_bins`.
Nothing is wrong on the server; take that path out of the list.

### What the jobs change

Since 1.53.0 every job that can run ACT on a host looks for old copies, with ACT on or off. That is the runbooks
(`use_act`), Service watch, fapolicyd, fapolicyd denials and the two approved-fix jobs. Each host is looked at once
per run. The tables below describe the default with `site_act_install: false`.

| What is at `/usr/local/bin/act` | What the job does |
|---|---|
| Nothing | nothing |
| A link to `/opt/act/act`, or into `/opt/act` | nothing |
| An old file, or a link elsewhere | `site_act_old_bin`: link (the default), delete or report |

**The installed ACT (1.70.1).** The same look checks `/opt/act/act` itself:

| What is at `/opt/act/act` | What the job does |
|---|---|
| Nothing | installs the jobs' ACT, when a copy is to be linked |
| The same file as the jobs' ACT (`vendor/act/act`, compared by sha256) | nothing |
| Another file, such as an older ACT | keeps it in `/opt/act/old` (0700, root, `act.<UTC time>.<sha256, first 8>`), then installs the jobs' ACT (0755) |
| A link | nothing |

The jobs' ACT is first put in a private folder of the job's own (0700, root, made in the host's temp folder, or in
`site_act_stage_dir`) and removed afterwards. Nothing is written in `/opt/act` until the folder has been opened and checked. A stage
that fails (the temp folder is full) is a `failed:` line for that host; the other jobs go on with their own work.

The old one is kept as a new file that is checked against the original before the new one is put in place with one rename. A
backup name that is taken gets a number, and a file there is never written over. When `/opt/act` or `/opt/act/old` is a link, the
job changes nothing there and says so. With `site_act_old_bin: report` the file stays in place.

The line says `updated /opt/act/act 0.6.25 -> 0.7.4, the old one kept at /opt/act/old/act.<...>.` In Check it says
`would update /opt/act/act 0.6.25 -> 0.7.4` and changes nothing. The update does not need a link to be made, and a host with
`python3` older than 3.6 is updated too. The jobs that run ACT on a host install it the same way (the file replaced when it differs).

- **link** keeps the old one in `/opt/act/old` (0700, root) as `act.<UTC time>.<sha256, first 8>`. Then it links
  `/usr/local/bin/act` to `/opt/act/act`. When ACT is not installed on the host yet, it installs it first.
- **delete** keeps the old one the same way, then removes it.
- **report** only says it.
- A host whose `python3` is older than 3.6 is not linked: typing `act` would fail there. The job says so, with the installed ACT version. RHEL 8's default Python 3.6 works.
- The job output and the report's *ACT old copies* section say what was found, with the old ACT version.
- In Check the job changes nothing and says what it would do.

**Saved models.** root's and each `/home` user's `~/.config/act/config.json` is read for `genai.model` only. The key
is never read out, printed or copied. A saved model that is not the jobs' is reported:

```text
web01: user jdoe's saved model is gemini-4-argon: `act` uses it when typed; the jobs pass their own.
```

`site_act_fix_user_model: true` rewrites that one key to the jobs' model. A backup goes beside the file, and its mode
and owner are kept.

**Your own install playbook.** If it copies ACT to `/usr/local/bin/act`, make it link instead:

```yaml
- name: act on the PATH, the jobs' ACT
  ansible.builtin.file:
    src: /opt/act/act
    dest: /usr/local/bin/act
    state: link
```

A copy there would be an old copy at the next job, and the two would undo each other.

Out of scope:

- Jobs that run ACT only on the AAP side: the VMware alarms, capacity and right-sizing analyses, VM deploy and
  *VM - ask a question*, ticket insights and the ticket review, the outage documents, the log analysis. The
  execution environment has no `/usr/local/bin/act`.
- The copy of ACT inside the VMware ask container.

## ACT for vCenter alarms (it runs on the AAP side)

`VM - alarms ACT analysis` ([VMWARE.md](VMWARE.md), "Alarms") uses ACT differently from the
health checks: ACT runs **inside the job's execution environment on the AAP node**, not on a
managed host, and only reads the evidence the job collected from vCenter (it runs no command).
So the ESXi hosts need nothing; the **AAP node** needs HTTPS to the model's URL, and the job checks
that first. It uses the same settings as everything else here: `site_act_provider`,
`site_act_models`, `site_act_url`, `site_act_env` (a proxy), `site_act_ca` (a CA file **in the
execution environment**, e.g. one from the project: `"{{ playbook_dir }}/files/ca/model-ca.pem"`),
and the **ACT model key** credential on its template.

The **log analysis** ([LOG_ANALYSIS.md](LOG_ANALYSIS.md): `Log analysis` for a group of Linux or Windows
servers or a vCenter appliance, `VM - vCenter log analysis` for vCenter and its ESXi hosts) works the
same way: the job reads the logs, groups the lines into patterns on the AAP side, and ACT explains the
top ones in evidence mode - one call per job, whatever the number of hosts.

## Write your own check (it works with the report, tickets and ACT automatically)

A check is a role named `check_<name>` that **adds findings** to `site_findings`. That is the whole
contract. As an example, here is a check that `/tmp` is not world-writable without the sticky bit.

1. Create `roles/check_tmp/defaults/main.yml`, with its settings and a comment saying what it
   checks:
   ```yaml
   ---
   # TMP: /tmp and /var/tmp must have the sticky bit (mode 1777).
   check_tmp_paths: [/tmp, /var/tmp]
   ```
2. Create `roles/check_tmp/tasks/main.yml`. Collect with read-only commands, and always use
   `changed_when: false` and `check_mode: false`: read commands then run in a dry run too.
   Turn what you saw into findings, and add them:
   ```yaml
   ---
   - name: tmp | modes
     ansible.builtin.command:
       argv: "{{ ['stat', '-c', '%a %n'] + check_tmp_paths }}"
     register: _tmp
     changed_when: false
     failed_when: false
     check_mode: false

   - name: tmp | findings
     ansible.builtin.set_fact:
       _tmp_findings: >-
         {%- set f = [] -%}
         {%- for line in _tmp.stdout_lines if line.split()[0] != '1777' -%}
         {%-   set path = line.split()[1] -%}
         {%-   set _ = f.append({'check': 'tmp', 'id': 'tmp:' ~ path, 'severity': 'warning',
                                 'summary': path ~ ' has mode ' ~ line.split()[0] ~ ' (expected 1777)',
                                 'hint': 'stat ' ~ path ~ '; findmnt ' ~ path}) -%}
         {%- endfor -%}
         {{ f }}

   - name: tmp | add them to this host's findings
     ansible.builtin.set_fact:
       site_findings: "{{ site_findings | default([]) + _tmp_findings }}"
   ```
3. Let the health check know it: in `playbooks/health_check.yml`, add `tmp` to `_health_sets`
   (to `weekly` and `all`), and add `tmp` to the survey choices of the Health check template.
4. Test it on one host: `ansible-playbook playbooks/health_check.yml -l <host> -e health_checks=tmp`.
   Then break the condition on purpose (`chmod 777 /tmp` on a test host) and check that the
   finding appears. A check that never fires proves nothing.

That is all. The report prints it, set_stats publishes it, ServiceNow tickets it (the `id` keeps
it on one ticket), and with `use_act=yes` ACT receives the summary and runs the `hint` as
evidence.

**Rules for a good finding:**

- `summary`: one line a person understands, with the number and the limit
  (`/var is 96% full (critical at 95%)`).
- `id`: stable across runs, with no numbers that change (`disk:/var`, not `disk:/var:96`).
  Otherwise every run opens a new ticket.
- `hint`: **read-only**, runs in under a minute (`timeout 60 ...`), and shows the cause, not
  just the symptom. It runs as root when ACT is on (Ansible runs it in `explain` mode and hands
  ACT the output), so never put a command that changes something there.
- `severity`: `critical` = act now (outage, security); `warning` = act soon.

## Use ACT in a playbook of your own

Any playbook that fills `site_findings` can hand them to ACT the same way:

```yaml
- name: My check
  hosts: my_hosts
  become: true
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: site_findings, tasks_from: start.yml}
    - ansible.builtin.include_role: {name: site_findings, tasks_from: run_check.yml}
      vars: {_site_check: tmp}                                 # runs roles/check_tmp
    - ansible.builtin.include_role: {name: site_act}
      when: use_act | default(false) | bool and site_findings | length > 0
    - ansible.builtin.include_role: {name: site_findings, tasks_from: report.yml}
```

`report.yml` goes last. It prints, publishes (for tickets and the approval workflow), and fails
the host when there are findings or a fix waits for approval.

## What ACT is told, and what it cannot do

- Its task: the findings (one line each), "find WHY, confirm it with evidence, give the exact
  fix; several findings may share one cause", plus your `site_act_extra_instructions`.
- `explain`: it runs nothing. Ansible ran the hint commands.
- `diagnose`: only commands ACT can prove are read-only run on their own. Everything else is
  refused and becomes a proposal.
- `self-heal`: in addition, only commands matching `site_act_allow`.
- Apply step: no model at all. The playbook runs only the approved commands, character for
  character, in order, and stops at the first one that fails. Run as *Check*, it only shows what
  it would run (a dry run: see WORKFLOWS_AND_SCHEDULES.md, "Rehearse it").
- Every run is recorded in the AAP job output. The ticket carries ACT's analysis. For the
  service-watch style incident log, see [SERVICE_WATCH_DEMO.md](SERVICE_WATCH_DEMO.md).
