# STIG drift: has a server moved away from its checklist?

A server is STIG'd, reviewed and its checklist accepted in STIG Manager. Then a package update, a
hand edit or another team's change quietly undoes a setting, and nobody knows until the next
assessment. The **STIG drift report** finds that on the next scheduled run.

- Each Linux host is **scanned** against the DISA STIG with OpenSCAP: `oscap` and the SCAP
  Security Guide's STIG profile for its RHEL version (scap-security-guide 0.1.82: RHEL 9 **V2R9**,
  RHEL 10 **V1R2**, RHEL 8 too). Or with **Evaluate-STIG**, if your checklists come from it (below).
  The scan's report, results and summary are **kept on the host**.
- The result is **compared with the host's checklist in STIG Manager** - read-only: the job never
  writes to STIG Manager - and with the **host's earlier scans** (every rule that ever passed on it).
- What moved is a finding; the hosts with one fail, so a workflow can open tickets. The report is
  emailed (`report_email_to`) and published (`report_web_dest`) like every other report.

Windows servers have their own template, the **Windows STIG drift report**: Evaluate-STIG on each
server, every STIG that applies, each checklist compared the same way ([Windows servers](#windows-servers)).
VMware has its own STIG tooling (the appliance).

To check only what STIG Manager has **Open or Not Reviewed** - after fixing hosts, or before updating the
checklist - run the **STIG recheck** ([below](#the-stig-recheck)): only those rules, in minutes.

## What it reports

| | When | Finding |
|---|---|---|
| **Drifted** | the scan fails a rule that STIG Manager has as **Not a Finding** (or **Not Applicable**), and the rule **passed on this host in an earlier scan** | yes: CAT I **critical**, CAT II and III **warning** (`check_stig_severity`) - every run until the host is fixed or the review changes |
| **New fail** | the scan fails a rule that **passed in an earlier scan** (and STIG Manager does not have it Open, nor as Not a Finding - that is drift) | yes, the same severities |
| Disagree | the scan fails a rule STIG Manager has as **Not a Finding**, and it has **failed in every scan of the host** - nothing moved that the job saw | no: report only (`check_stig_disagree_severity`: `low` lists it as a Low finding, `warning` or `critical` makes it a finding). Below: "When OpenSCAP and DISA's checks do not line up" |
| Fixed, still Open | the scan passes a rule STIG Manager still has **Open** - the checklist is behind | no: report only, shown as **Low**. Update the review (and close its POA&M item) |
| Left out | a rule in `check_stig_ignore_rules` fails | no: listed, so the list is seen |
| No review | the scan fails a rule STIG Manager has no review for | no: report only |
| By hand | a rule the checklist has a review of that the scan gives no result for (DISA's manual checks) | no: counted per host |
| Not compared | the host's asset was not found in STIG Manager, or matched two | `check_stig_stigman_missing_severity` (warning; or `none`) |
| Not scanned | no `oscap` or no STIG content on the host (Evaluate-STIG: not there, or no checklist of the host's RHEL STIG), or the scan failed | warning |

The report, on the website (atlas) and in the email: the tiles, **Start here** - one card per **CAT I** rule that
drifted or fails new (at most 6): the rule, its host, when it last passed, STIG Manager's review, and the command that
checks it again on the host (`sudo oscap xccdf eval --profile ... --rule ...`, with a **Copy** button on the
website); no CAT I moved, no Start here - then a table per kind above (CAT II and III there), each rule's CAT, the scan's result and STIG Manager's as
chips with their icon (the drifted rule's **Fail** beside STIG Manager's **Not a Finding**), every host with its
counts, and the hosts with nothing to report under *Healthy* with a check mark.

### Each rule's check text and fix text (1.73.0)

Every table of rules (drifted, new fails, disagree, fixed and still Open, left out, no review; the STIG recheck's
tables too) gives each rule DISA's **Check text** and **Fix text**:

- **On the website** (atlas, brief and ops): a rule's row opens to its two texts. The page stays short.
  - **Copy check** and **Copy fix** copy that text's command lines only, without the `$` or `#` prompt. They never
    copy the prose, a file's lines or the output the check shows.
  - A text with no command has no Copy button. One muted line says *No command in this text*.
  - Windows: the quoted command after *Enter* or *Run* (`AuditPol /get /category:*`, `Get-ADUser ...`), and a command
    after *run the following command:*. Windows to open (`gpedit.msc`, `dsa.msc`) are not commands.
  - Windows registry checks: Copy check copies `reg query "<Registry Hive>\<Registry Path>" /v <Value Name>`, the
    command that reads that value. A fix text gets no made-up command.
  - Printed: the rules you opened print with their texts, without the buttons.
- **In the email** and the other looks (standard, command, portal, glass): each rule once, under its table, folded.
  - Each text shows its command lines by themselves, or *No command in this text*.
  - The email keeps the first 700 characters of a text and the first 40 rules of a table. The rest are on the website
    and in the workbook.
- **In the workbook**: a *Check text* and a *Fix text* column, in full.

Where the texts come from:

- **STIG Manager**: one read of each STIG revision's rules (`/stigs/<STIG>/revisions/<revision>/rules` with the
  projections `check` and `fix`). Only the rules the report lists are kept. The client needs the scope
  `stig-manager:stig:read`, as the STIG recheck does already.
- **Evaluate-STIG's checklist** (CKL or CKLB): it carries DISA's texts. They are kept for a rule that fails, and no
  read is made for it.
- A rule with no text (OpenSCAP without STIG Manager, or a rule STIG Manager does not have) gets no text block.
- The job output says how many: *Check and fix text: 2 rules have them on the report (2 of the 4 asked read from STIG
  Manager)*.
- The texts never hold the report up. All their reads get `check_stig_rule_texts_timeout` (120 seconds) together.
  The first read that fails stops them: no answer in time, HTTP 5xx, or a client without the scope. A STIG revision
  that STIG Manager does not have (HTTP 404) is skipped.
- Then the report is made without those texts, and one line under its first table of rules says why.
- `check_stig_rule_texts: false` turns it off.

A rule is matched with STIG Manager by its **STIG rule ID** (`SV-257985`), whatever the revision
(`SV-257985r1069364_rule` in the scan, `SV-257985r1045000_rule` in an older checklist): a new STIG
release does not break the comparison. Only the reviews with a status in `check_stig_stigman_statuses` count as the
checklist (saved, submitted, accepted - a rejected review does not); `[accepted]` is stricter.

**All zeros on a host** means the scan and the checklist agree: every rule that fails is Open in STIG Manager already
(known, not a difference), and nothing that passed before fails now. The job shows only what moved or disagrees, not
the host's known open findings.

The first scan of a host has nothing of its own to compare with: a rule STIG Manager has as Not a Finding that fails
in it is listed under **Disagree**, not as drift - the job cannot tell whether it moved before that scan. From then
on, a rule that passed and fails later is drift (with STIG Manager) or a new fail (without). The same goes for a host's
first scan with another scanner (`check_stig_scanner`). With rules in Disagree and none drifted, the report's card says
**No drift - but the scan and the checklist disagree** and how many (before 0.45.4 it said every host passes). To have
them fail the job - the scan says Open, the checklist says Not a Finding - set `check_stig_disagree_severity: warning`
(or `critical`) in `all.yml`.

## When OpenSCAP and DISA's checks do not line up

OpenSCAP does not run DISA's checks: the SCAP Security Guide has its own (`sshd_disable_root_login`), each naming the
DISA STIG rules it covers by their SV id. That is what the job compares by. Measured on scap-security-guide 0.1.82's
STIG profile:

| | RHEL 9 (V2R9) | RHEL 8 (V2R8) | RHEL 10 (V1R2) |
|---|---|---|---|
| SCAP checks in the profile | 481 | 397 | 473 |
| STIG rules they cover | 440 | 366 | 434 |
| Several SCAP checks for one STIG rule (the worst result counts) | 17 rules | 22 rules | 15 rules |
| One SCAP check for several STIG rules (its result counts for each) | 8 checks | 9 checks | 5 checks |
| SCAP checks that name no STIG rule (`enable_authselect`: listed as itself) | 1 | 1 | 0 |

Where they still do not line up, and what the job does:

- **DISA's manual checks** (a document, a procedure, an approved list) have no SCAP check. The scan never gives them
  a result, so they are never compared: the every-host table counts them under **By hand** - the checklist's reviews
  the scan has nothing for.
- **OpenSCAP checks a rule another way than DISA's check text.** A reviewer marked it Not a Finding - the site meets
  it another approved way - and OpenSCAP fails it every scan. Such a rule never passed on the host, so it is listed
  under **Disagree**, report only, and not as drift. Look at each once: fix the host, set the review to Open, or - if
  OpenSCAP is wrong for your site - add it to `check_stig_ignore_rules`:

  ```yaml
  # group_vars of those hosts, or all.yml
  check_stig_ignore_rules:
    - V-257779                  # our banner is set by the login portal (review 2026-10-30)
    - RHEL-09-271010            # a STIG id works too, or the SCAP check's name: dconf_gnome_banner_enabled
  ```

  A rule on that list is never a finding; when it fails it is listed under *Left out on purpose*, so the list is seen
  and can be cut when a newer scap-security-guide fixes the check. A tailoring file (`check_stig_tailoring`) is the
  other way: the scan then does not run the check at all.
- **The checklist is on an older STIG release** than the scan (the every-host table shows both, *V2R7* and *V2R9*):
  a rule new in the scan's release has no review - listed under *Fails STIG Manager has no review for*.
- **Before 0.44.0**, a SCAP check that covers several STIG rules gave a result to the last one only: 7 STIG rules of
  RHEL 9 (the GNOME ones) and 11 of RHEL 8 (FIPS crypto policy, faillock, empty passwords) were never compared.
  They are now.

### Closer to the checklist: DISA's own SCAP benchmark

If your checklists were filled from SCC (SCAP Compliance Checker) or Evaluate-STIG, scanning with the same **DISA SCAP
benchmark** brings the job's results closer to them: its rules are DISA's (their ids are the SV ids), with nothing to
map. Get the RHEL SCAP 1.3 benchmark zip from cyber.mil, put its XML in your repository, list its profiles with
`oscap info` and set:

```yaml
check_stig_datastream_src: files/stig/<the benchmark's XML>     # copied to the host first
check_stig_profile: xccdf_mil.disa.stig_profile_MAC-1_Classified # a profile oscap info lists
```

DISA's benchmark may check fewer rules automatically than the SCAP Security Guide's profile (the rest count under *By
hand*), and the report's STIG column then shows no release (it is read from the profile's title). Run it once as
**Check** with a Limit of one host before you schedule it; the rules that passed before carry over (they are kept by
SV id).

### Evaluate-STIG instead of OpenSCAP

If your checklists in STIG Manager are filled by **Evaluate-STIG**, scan with it too: the job then compares DISA's
own checks (and your answer files) with the checklist, so the *Disagree* rows that come from OpenSCAP checking a rule
its own way go away. The rest of the job is the same: the comparison with STIG Manager, the host's earlier scans,
the findings and the report.

```yaml
# all.yml, or the template's Variables
check_stig_scanner: evaluate_stig
check_stig_evaluate: /opt/Evaluate-STIG          # the folder it is in on your hosts (or the script's own path)
check_stig_evaluate_select: {"8": RHEL8, "9": RHEL9}   # optional: scan only the RHEL STIG (faster)
check_stig_evaluate_args: ["--AnswerKey", "SITE"]  # optional: your own arguments (answer key, scan type ...)
```

- The job runs `Evaluate-STIG_Bash.sh` (found in that folder or in its `Src/Evaluate-STIG`; `Evaluate-STIG.ps1`
  with `pwsh` if there is no Bash script) as root, with `--Output CKLB --OutputPath` a folder of its own that is
  deleted after. Your own Evaluate-STIG runs and their output are not touched, and nothing is sent to STIG Manager.
- It reads the checklist of the host's RHEL STIG (`check_stig_stigman_benchmarks`: `RHEL_9_STIG` ...); the other
  STIGs Evaluate-STIG scanned are left. **Not a Finding** is a pass, **Open** a fail, **Not Applicable** not
  applicable, **Not Reviewed** is counted *By hand*.
- `check_stig_evaluate_select` gives `--SelectSTIG` for each RHEL version: use the short names your Evaluate-STIG
  lists. Without it Evaluate-STIG scans every STIG that applies to the host, which takes longer.
- Evaluate-STIG already runs on its own schedule? `check_stig_evaluate_read: /opt/STIG_Compliance` reads the newest
  checklist (`.cklb` or `.ckl`) it wrote under that folder instead of running it. The job is then only as fresh as
  that checklist.
- On the report, the scan's column says *V2R10 (Evaluate-STIG)*. A **Start here** card shows what Evaluate-STIG found
  for the rule (its finding details) instead of an `oscap` command, and the rule's checklist is kept on the host
  (`<time>_results.cklb.gz`, which STIG Manager imports). The Disagree table's last column has the first line of
  what it found; **What Evaluate-STIG found - in full**, below the tables, has all of it for every drifted, new and
  disagree rule (up to 4,000 characters each). Evaluate-STIG's own header in it - *Evaluate-STIG 1.2607.0
  (Scan-RHEL8_Checks) found this to be OPEN on ...*, its *ResultHash* and the `~~~~` and `----` lines - is left out.
- **Switching scanners starts the history again.** The first run with the other scanner is not compared with the
  scans before it: each scanner checks rules its own way, and a rule one passed and the other fails is not drift.
  The every-host table says so for that run.
- **Its own schema check rejects a checklist** - it prints `'<host>_RHEL8_V2R7_<time>.cklb' : failed schema validation.
  Moving to /tmp/Evaluate-STIG/Bad_CKL` and leaves none in the results; a check of its that failed (`Scan-RHEL8_Checks
  (Get-V244531) : Failed`) can do that. The job then reads that checklist from where it was moved, and the every-host
  table says so, with the checks that failed and Evaluate-STIG's log: look there, and report it to Evaluate-STIG's
  team as its output asks. `check_stig_evaluate_rejected: false` lists the host as not scanned instead;
  `check_stig_evaluate_output: CKL` asks for the older XML checklist, if your version writes that one right.
- Evaluate-STIG needs PowerShell 7 (`pwsh`) on the host and takes longer than OpenSCAP: raise `check_stig_timeout`
  (1800 seconds) if a host needs more. The job never installs or updates Evaluate-STIG.

### Answer files from a Windows share (Linux)

If your Evaluate-STIG answer files live on a Windows file share, the job can copy them to each Linux host before
Evaluate-STIG runs. That way every scan uses the same, current answers. It applies to the STIG drift report and the
STIG recheck. Windows servers are not touched: their own Evaluate-STIG run uses their answer files.

```yaml
# all.yml, or the template's Variables
check_stig_evaluate_answers: '\\fileserver.yourdomain.mil\stig\AnswerFiles'   # or a folder in your repository: files/stig/answers
```

Then attach a **Windows file share** credential (`aap/credential_types/windows_share.yml`) to the template. Its account
needs only Read on the share and the folder; write the user name as `user@YOURDOMAIN.MIL`.

What happens on each run:

1. **The share is read once**, from the AAP side, over SMB (smbprotocol in the execution environment). Nothing is
   mounted, and nothing on the share is written. It takes the `.xml` files of that folder
   (`check_stig_evaluate_answers_patterns`), not its sub-folders.
2. **They are copied to each host**, into a root-only folder made for this run.
3. **Evaluate-STIG is given that folder** (`--AFPath`, `check_stig_evaluate_answers_arg`). The job first checks that
   your Evaluate-STIG has that option: run `Evaluate-STIG_Bash.sh --help` on a host to see its name, and set
   `check_stig_evaluate_answers_arg` if it is spelled otherwise.
4. **The folder is removed after the scan**, on the host and on the AAP side. Nothing is kept, and a Check run copies
   them just the same.
5. **The report says it**: `with 2 answer files from \\fileserver.yourdomain.mil\stig\AnswerFiles; 42 rules answered
   from them (answer key DEFAULT)`, in the every-host table and the job output.

**Were they used?** The job output says it at each step. Search it for `answer files`:

```
answer files: USED - read from \\fileserver.yourdomain.mil\stig\AnswerFiles, copied to each host for this run
2 answer file(s) from \\fileserver.yourdomain.mil\stig\AnswerFiles as svc_stig@YOURDOMAIN.MIL: RHEL_9_STIG.xml, Firefox.xml
RHEL_9_STIG.xml - 48211 bytes, changed 2026-10-30 14:05 UTC, SHA-256 9f2c...
web01.yoursite.mil: given 2 answer file(s) from \\fileserver.yourdomain.mil\stig\AnswerFiles; 42 rules answered from them (answer key DEFAULT)
```

- **`NOT USED - ...`** says why: the scanner is OpenSCAP; `check_stig_evaluate_answers` is not set *in this run* (look
  at the job's Details, Variables - a value in `all.yml` needs the project synced after the edit); or
  `check_stig_evaluate_read` is set (the job reads the checklist Evaluate-STIG already wrote, and runs nothing).
- **The SHA-256** is the file's own: compare it with the file on the share (`Get-FileHash` in PowerShell) to see that
  the job read the current one.
- **Rules answered from them** are the rules whose checklist entry says an answer file answered them (Evaluate-STIG
  writes *Evaluate-STIG answer file for Key 'DEFAULT' ...* in the rule's comment). **None answered** is a warning for the
  host in the report: each answer file names the STIG it answers (`<STIGComments Name="...">`, as Evaluate-STIG's
  `--ListSupportedProducts` names it) and holds answer keys - `DEFAULT`, or one you give with
  `check_stig_evaluate_args: ["--AnswerKey", "SITE"]`. A file for another STIG, or another key, answers nothing here.

### Which answer files were used (1.77.1)

Every report made from an Evaluate-STIG run (the STIG drift report, the recheck, and *STIG answer keys - try my
answer file*) shows the answer files after *Every host* (Try my answer file: after its results, in place of its own
list of your files). It does this whether the files came from your share or from Evaluate-STIG's own `AnswerFiles` folder.

- **Answer files - what Evaluate-STIG was given, and what it used**: one row per file.
  - Columns: its STIG (`STIGComments Name`), how many rules it has, its keys, when it changed, the first 12 characters
    of its SHA-256, where it came from, and **Answered** (how many rules it set, on how many hosts).
  - A file that answered nothing is said, not a warning: *none on 2 hosts of its STIG*, or *none - no host of its
    STIG*.
- **Answer files - the same rule in two files**: shown when two files answer the same rule for the same key.
  - Both give the same answer: *same answer in both* (Info).
  - They differ (another ExpectedStatus or status): **differ**, a warning. Keep each rule in one file.
  - *Evaluate-STIG used* names the file the checklist names, on which hosts.
- **Rules answered from an answer file**: each rule, the status it set, and *file · key*.
  - *Named in the checklist*: Evaluate-STIG wrote the file's name with the rule.
  - *Matched*: the checklist names only the key; one file has this rule and key with the status set. Most likely
    that one, not certain.
  - The first `check_stig_list_max` rows; the workbook has all.
- **Answer files - the folder could not be read**: shown when a host's answer-file folder could not be listed. The
  scan itself still counts.
- **How the answer files are read**: a short note, last on the page.

The email has one line, for example *Answer files: 4 files given (3 STIGs), 68 rules answered, 1 conflict*. The
workbook (`report_email_xlsx`) has three sheets: *Answer files*, *Answer files - same rule*, *Answer files - rules*.

Only names, Vuln IDs, keys and statuses are read from a file: never its comments or its code. A file must be UTF-8 (or
ASCII): another encoding is *not read: not UTF-8*, and one with a DTD is *not read: has a DTD*. A file that is not
valid XML says where (*XML error at line 4, col 12*), never what is there. A status that is not one of the four is
*invalid status*. A rule counts as answered only when Evaluate-STIG's own marker (`AFMod` true) or words say so; a
marker with no `AFMod` (an older Evaluate-STIG): its words decide. An empty file is not read. A file's SHA-256 is of
what was read (on Windows, a copy taken first). With `check_stig_evaluate_read` the files listed are those in
Evaluate-STIG's folder now; what it had when it wrote the checklist is not known. Windows servers (the Windows STIG
drift report and recheck): the files in Evaluate-STIG's own `AnswerFiles` folder on the server (or the `-AFPath` in
`win_check_stig_evaluate_args`).

**If the share cannot be read** (it is down, the password is wrong, the folder is not there), Evaluate-STIG is **not
run**. Each host is then listed as not scanned, with the reason and what to check. Scanning without the answers would
mark Open everything they answer, and that would show as drift.

| Setting | Default | |
|---|---|---|
| `check_stig_evaluate_answers` | empty: none copied | the share's folder (`\\server\share\folder`, `smb://server/share/folder`), or a folder on the AAP side |
| `check_stig_evaluate_answers_arg` | `--AFPath` | Evaluate-STIG's option for the answer files' folder |
| `check_stig_evaluate_answers_patterns` | `["*.xml"]` | the files taken (any case) |
| `check_stig_evaluate_answers_auth` | `negotiate` | Kerberos, else NTLM; a FIPS execution environment needs Kerberos: `user@YOURDOMAIN.MIL` and the server's full name |
| `check_stig_evaluate_answers_max_files`, `_max_mb` | 500, 20 | more files, or a larger one: not read (a wrong folder) |

### How much each scanner checks

Measured against DISA's releases of 30 Sep 2026:

| | RHEL 9 V2R10 | RHEL 10 V1R3 |
|---|---|---|
| STIG rules | 445 (29 CAT I) | 435 (31 CAT I) |
| OpenSCAP, scap-security-guide 0.1.82 | 440 | 433 |
| DISA's SCAP benchmark | - | 396 (V1R1) |

The scap-security-guide 0.1.82 has no check for these rules, so OpenSCAP leaves them *By hand*:

- **RHEL 9:**
  - SV-288833: DoW-approved encryption in the OpenSSL package (CAT I);
  - SV-257782: the hardware random number generator;
  - SV-257823: the system files' hashes;
  - SV-258228: logon UIDs protected from change;
  - SV-288832: auditing useradd.
- **RHEL 10:**
  - SV-288827: OpenSSL (CAT I);
  - SV-288828: useradd.

Evaluate-STIG checks what DISA's content lets it.

## On the host

`check_stig_dir` (`/var/lib/site-automation/stig`, root-only):

```text
20261024T184350Z_report.html       oscap's HTML report (open it in a browser: every rule, why it failed, the fix)
20261024T184350Z_results.xml.gz    the XCCDF results (STIG Manager and eMASS can import them); Evaluate-STIG: _results.cklb.gz, its checklist
20261024T184350Z_summary.json      one result per STIG rule, and every rule that passed on the host so far: what the next scan is compared with
latest-report.html, latest-summary.json
```

The last `check_stig_keep` (10) scans are kept. A dry run (Job type **Check**) scans and compares
but keeps nothing. A scan takes from a few seconds to a few minutes and only reads; it runs as root
(`become`).

## STIG Manager: the login and finding each host's asset

The job logs in as a **Keycloak client** with the client credentials grant - your **autostig**
client, or another one. Give it:

- the scope `stig-manager:collection:read` (or `stig-manager:collection`);
- a grant in each collection to read, for its service account user (`service-account-autostig`):
  **Full** sees every asset in the collection; **Restricted** sees only the assets and STIGs
  assigned to it, so a host whose asset it was not given is reported as not found. With only the
  read scope, the token cannot write whatever the grant.

In AAP, attach a **STIG Manager API** credential (`aap/credential_types/stigman_api.yml`: the token
URL, the client ID, the secret) to the template, and set `check_stig_stigman_api`:

```yaml
check_stig_stigman_api: https://stigman.example.mil/api
# from the command line instead of the credential (keep the secret in a vault):
# check_stig_stigman_token_url: https://keycloak.example.mil/realms/stigman/protocol/openid-connect/token
# check_stig_stigman_client_id: autostig
# check_stig_stigman_client_secret: "{{ vault_stigman_secret }}"
```

Only GET requests reach STIG Manager (and one POST to Keycloak for the token). Behind nginx with
`ssl_verify_client optional` the API answers the token without a client certificate. A private CA:
`check_stig_stigman_ca_path`.

**The right asset in the right collection.** Set each host's collection where your hosts are
grouped - group_vars, host_vars, or the inventory's variables in AAP:

```yaml
# inventory group rhel_servers
check_stig_stigman_collection: RHEL Servers
```

The job then looks for the host's asset only there: an asset whose **name or FQDN** is the host's
inventory name, then its short name (`web01` for `web01.example.mil`), case-blind, assigned the host's
STIG (`check_stig_stigman_benchmarks`: `RHEL_9_STIG` for RHEL 9 ...). An asset named differently:
`check_stig_stigman_asset: WEB01-PROD` for that host. Without a collection, every collection the client
can read is searched (or only `check_stig_stigman_collections`), except the collections named in
`check_stig_stigman_collections_exclude` (default `Archive*`, `Base*`, `Watcher*`, `Eval-STIG*`, `SCA*`, `* SCA*`, `*_SCA*`: archive and
copy collections; `*` and `?`, any case; `[]` = none left out). A host that still matches assets in two of them is
listed - *2 assets match: web01 in RHEL Servers, web01 in Lab* - and not compared until its collection is set (a
collection set for the host is used even when the exclude list names it).

The report's every-host table shows what was matched - *RHEL Servers / web01 (V2R7)*, the
collection, the asset and the checklist's STIG revision - beside the scan's (*V2R9*).

## Setting it up

1. On the hosts: `openscap-scanner` and `scap-security-guide`, from your RHEL repositories
   (Satellite). Or `check_stig_install: true` installs them on the first run. With Evaluate-STIG: it and `pwsh`.
2. In STIG Manager: the client and its grants (above).
3. In AAP: the job template (docs/SETUP_AAP.md, "STIG drift report"): `playbooks/stig_drift_report.yml`,
   the machine credential and the STIG Manager API credential; `aap/extra_vars/stig_drift_report.yml`
   has its settings.
4. Run it once as **Check** with a Limit of one host, then for real, then schedule it weekly - as
   workflow 33, with the tickets step after it ([WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#33-stig-drift-weekly))
   - and in the patching workflow after the patch job.

## Windows servers

`playbooks/win_stig_drift_report.yml` (the **Windows STIG drift report** template) does the same on
Windows, with Evaluate-STIG - there is no free SCAP content for Windows to run OpenSCAP with:

- **Evaluate-STIG runs on the server as SYSTEM**, in a one-time scheduled task the job deletes after
  (`win_check_stig_run_as: task`): outside the WinRM session's memory and time limits, with the rights
  Evaluate-STIG wants. It writes CKLB into a folder of the job's own (deleted after); **every STIG that
  applies** is scanned - Windows Server 2019, 2022 or 2025, Defender, Firewall, .NET, IIS, Edge, and so on -
  unless `win_check_stig_evaluate_select` names some (Evaluate-STIG's short names, `-SelectSTIG`).
- **Where it is (picks ONE copy)**: `win_check_stig_evaluate` (its folder, e.g. `C:\Evaluate-STIG`). Empty, the job
  collects every copy it finds across scheduled tasks that run `Evaluate-STIG.ps1` and folders named `Evaluate-STIG*` on
  the local drives (four levels down; `C:\Users\admin\Desktop\Evaluate-STIG` is four), reads each copy's version from
  `Evaluate-STIG.ps1` or its module manifest, and picks the **newest version**. Other copies are **not** a reason to
  refuse: they are listed in the report as *older copy at `<path>` (`<version>`) - not used; remove it* and are never
  deleted. Not found, the server is listed as not scanned, with where it looked and what to set.
- **Folder permissions before running as SYSTEM (`win_check_stig_evaluate_fix_acl`, default `true`)**: Evaluate-STIG is
  run as SYSTEM only when nobody besides SYSTEM and Administrators owns or can write to the chosen folder and everything
  in it (and no parent folder lets non-admins delete or replace it). When the chosen folder itself (or files in it) lets
  another account write or own it — common when Evaluate-STIG is unpacked under `C:\ProgramData` or `C:\Admin` where
  `BUILTIN\Users` inherits create/write rights — and `win_check_stig_evaluate_fix_acl: true`, the job locks down **only
  the chosen Evaluate-STIG folder** (never anything outside it) using language-independent SIDs:
  - Owner: `Administrators` (`S-1-5-32-544`) on the folder and everything in it
  - ACL: `SYSTEM` (`S-1-5-18`) Full, `Administrators` (`S-1-5-32-544`) Full, `Users` (`S-1-5-32-545`) ReadAndExecute,
    inheritance off, applied to the chosen folder and everything inside it
  - Re-verifies permissions afterward; if the folder (or a parent folder above it) is still unsafe, it refuses as before.
  - In **Check mode** (`--check`): reports *"would fix the permissions of `<folder>`"* along with the account and rights
    that were wrong, changes nothing, and does **not** run Evaluate-STIG as SYSTEM.
  - The report lists per server: the folder, what was wrong (which account and rights), and what was changed (and any
    older copies found).
  - Set `win_check_stig_evaluate_fix_acl: false` for the old behaviour (refuse without changing permissions).
- **Or read what it already wrote**: `win_check_stig_evaluate_read: auto` reads the checklists your own
  Evaluate-STIG runs leave - the folder its scheduled task writes to (`-OutputPath`), else its default,
  `C:\Users\Public\Documents\STIG_Compliance` - or name a folder. Each STIG's newest checklist of this
  server is read (its own `<server>\Checklist` folder; never `Previous`, never another server's); the
  report says the checklist's date (*its checklist of 2026-10-29*). Drift is then as fresh as your runs.
- **Each checklist is a result of its own**: a STIG, or a STIG of one IIS web site or database instance.
  Its rows read *win01 - Microsoft Windows Server 2022*, its findings name it, and it is kept in its own
  folder on the server (below).
- **STIG Manager**: the server's asset (`check_stig_stigman_asset`, `check_stig_stigman_collection` - the
  same settings and credential as Linux) and each STIG of it. A **web site or database checklist** is the
  asset STIG Manager named when it imported it: `<server>-<site>-<instance>`, `NA` for none
  (*win01-Default Web Site-NA*). A STIG the asset **does not have** in STIG Manager (Evaluate-STIG scans more
  than a site may track) is listed - *not compared: the asset win01 (Windows Servers) does not have
  MS_Edge_STIG assigned* - and is **no finding**. The server's asset not there at all is one finding for
  the server, not one per STIG.
- Drift, new fails, disagree, fixed but Open, left out (`check_stig_ignore_rules`), the severities and the
  report are the Linux ones; the `check_stig_*` settings for STIG Manager and the findings apply to both.

On the server, `win_check_stig_dir` (`C:\ProgramData\site-automation\stig`, only SYSTEM and
Administrators can open it; a folder that is there already is used only when SYSTEM, the Administrators or the
job's own account alone own and can change it and everything in it - else the server is not scanned and the
report says who else can), one folder per checklist:

```text
Windows_Server_2022_STIG\20261030T120500Z_summary.json     one result per rule, and when each last passed
Windows_Server_2022_STIG\20261030T120500Z_checklist.cklb   Evaluate-STIG's checklist (STIG Manager imports it)
Windows_Server_2022_STIG\latest-summary.json
IIS_10-0_Site_STIG_Default_Web_Site\...
```

Setting it up: the **Machine (Windows)** credential (an administrator - the scheduled task runs as SYSTEM)
and the **STIG Manager API** credential on the template ([SETUP_AAP.md](SETUP_AAP.md#windows-stig-drift-report)),
`aap/extra_vars/win_stig_drift_report.yml`; run it once as **Check** with a Limit of one server (it runs
Evaluate-STIG and compares, keeps nothing), then for real, then weekly. The Windows health check runs it
when asked by name (`health_checks: [stig]`).

| Setting | Default | |
|---|---|---|
| `win_check_stig_evaluate` | empty: newest found | Evaluate-STIG's folder on the server (or `Evaluate-STIG.ps1`); empty picks the newest version found and lists older copies |
| `win_check_stig_evaluate_fix_acl` | `true` | lock down only the chosen Evaluate-STIG folder's owner/ACL (SIDs, inheritance off) before running as SYSTEM, then re-verify; Check mode reports only; `false` = refuse |
| `win_check_stig_evaluate_read` | empty: run it | `auto`, or a folder: read the checklists it already wrote |
| `win_check_stig_evaluate_select`, `_exclude`, `_args` | `[]` | `-SelectSTIG`, `-ExcludeSTIG` (short names), your own arguments (`-ScanType`, `-AnswerKey`) |
| `win_check_stig_run_as` | `task` | `direct`: in the job's WinRM session, as its user |
| `win_check_stig_timeout` | 3600 | seconds Evaluate-STIG may take (all STIGs: five to thirty minutes) |
| `win_check_stig_search`, `_search_depth` | the local drives, 4 | where and how deep to look for it |
| `win_check_stig_dir`, `win_check_stig_keep` | `C:\ProgramData\site-automation\stig`, 10 | where the scans are kept, and how many per checklist |

### Troubleshooting: Windows Evaluate-STIG permissions and multiple copies

- **"Evaluate-STIG was found, but it is not run as SYSTEM: others than SYSTEM and the Administrators can change it" (`BU (DCLCRPCR)`, `BU (LC)`, `BU (DC)`):**
  - Default behaviour (`win_check_stig_evaluate_fix_acl: true`): the job fixes the chosen Evaluate-STIG folder's owner (`S-1-5-32-544`) and ACL (`S-1-5-18` Full, `S-1-5-32-544` Full, `S-1-5-32-545` ReadAndExecute, inheritance off) automatically and re-verifies before running. Run once in Check mode to preview (*"would fix the permissions of `<folder>`"*).
  - If the server is still refused after fixing:
    1. Check the **Evaluate-STIG folder permissions** table in the report for **What was wrong**.
    2. If a **parent folder above** the chosen Evaluate-STIG folder allows non-admins to delete or rename subfolders (e.g., `C:\Shared: BU (...)`), the job refuses on purpose because it never touches anything outside the chosen Evaluate-STIG folder. Move Evaluate-STIG under a safe parent folder such as `C:\ProgramData\Evaluate-STIG` or tighten the parent folder by hand.
    3. If the chosen folder (or an item inside it) is a symbolic link or junction, or a file inside it could not be updated, inspect it and remove links or fix the locked file.
    4. If `win_check_stig_evaluate_fix_acl: false` is set, either set it back to `true` or tighten the folder by hand with `icacls`.
- **"older copy at `<path>` (`<version>`) - not used; remove it":**
  - The server has more than one Evaluate-STIG installation (for example `C:\Admin\Evaluate-STIG-Q3-2023` beside `C:\ProgramData\Evaluate-STIG`). The job automatically picked the newest version and never deletes older copies; remove the old folder on the server to keep a single copy.

## The STIG recheck

`playbooks/stig_recheck.yml` (Linux) and `playbooks/win_stig_recheck.yml` (Windows) - the **STIG recheck** and
**Windows STIG recheck** templates - answer "is what STIG Manager says is open still open?" without a full scan:

1. **STIG Manager is read first** (read-only): each host's rules it has **Open** (a review that counts,
   `check_stig_stigman_statuses`) or **Not Reviewed** (no review that counts - none, Not Reviewed, or one that was
   rejected). Linux: the host's RHEL STIG. Windows: every STIG of the server's asset **and of its web site and
   database assets** (`<server>-<site>-<instance>`, as STIG Manager names them when it imports a checklist).
   `check_stig_recheck: [open]` leaves the Not Reviewed out.
2. **Only those rules are checked on the host**: Evaluate-STIG with `-SelectVuln` and the rules' V-numbers (Linux
   and Windows), or `oscap` with a `--rule` for each of their SCAP checks. The scanner and its settings are the
   drift report's (`check_stig_scanner`, `check_stig_evaluate*`, `win_check_stig_*`). An Evaluate-STIG from before
   `-SelectVuln` runs in full - the same answers, a full scan's time - and the report says so (*checked: in full*);
   so does one that writes no checklist when given `-SelectVuln` (a version that wants `-SelectSTIG` with it): it runs
   once more, in full, and the report says what it printed the first time.
3. **Each rule is sorted**, and the report says what to do in STIG Manager:

| | STIG Manager | The host now | Do |
|---|---|---|---|
| Fixed | Open | passes | set the review to Not a Finding (close its POA&M item) |
| Not Applicable now | Open | Not Applicable | set it to Not Applicable |
| Answered | Not Reviewed | pass, fail or n/a | set it as the scan says (a fail is Open: fix it or put it on the POA&M) |
| Still open | Open | fails | the review is right. With workflow 37 (1.69.1, `check_stig_update_refresh`): written again with today's date |
| Set by a person since our Open (1.69.1) | Not a Finding or Not Applicable, set by hand after the recheck wrote Open | fails | never written - listed: check which is right (a false Open, or a finding set aside) |
| Manual review | Open or Not Reviewed | no answer (DISA's manual checks; a rule not in the scan's STIG revision) | a person reviews it |
| Held back | Open or Not Reviewed | an answer to **a rule that changed** since the scan's STIG (below) | update Evaluate-STIG (or carry forward, below) |

**The scan's STIG revision and STIG Manager's** (since 0.67.0). Evaluate-STIG checks with the STIG content of its own
release; STIG Manager with the revision your collection uses. When they differ - *V2R8 (Evaluate-STIG)* beside
*... (V2R9)* in the *Every host* table:
- **A rule DISA added** in the newer revision (V-288829, say) is not in the older one at all: *Manual review*, "not in the
  scan's checklist".
- **A rule DISA changed** gets a new rule id (`SV-230223r1017xxx_rule`), and STIG Manager does **not** carry its review
  over to the new revision: it shows *no review* there, though the old revision still has the answer and comment.
  The recheck compares the rule's id in the scan with STIG Manager's: when they differ, the scan answered the old
  check, so its answer is **never written** - **Held back** (since 0.69.0 a tile, a section and an *Every host* column
  of their own; 0.67.0 counted them under Manual review), "the rule changed - the scan checked ..., STIG Manager has
  ..." (without the ids to compare, a rule of a scan of another revision is held back the same way). The *Every host*
  row is amber and says how many; the job's output has a *REVISION* line. They need a newer scan, not a person.
- **A rule that did not change** has the same id in both: written as before.
- *STIG Manager* says the earlier revision's review beside *no review*: *no review in V2R9 - V2R8: Not a Finding
  (accepted)*.

The fix is on the host: **update Evaluate-STIG** (`check_stig_evaluate`) to a release with the revision STIG Manager
uses (and add answers for its new manual rules to your answer files), then run the recheck again.

**Until then: carry forward** (since 0.69.0, off by default). With `check_stig_recheck_carry_forward: true`, a held-back
rule that STIG Manager has **no review** of in its revision is written after all when the review of the rule's
earlier revision **counts** (`check_stig_stigman_statuses`) and **says what the scan says** - Not a Finding and the scan
passes, or Not Applicable and the scan says n/a. It goes through the approval like the rest, in a section of its own
(*4. Carried forward from an earlier revision*), to the rule of STIG Manager's revision, with the comment *Carried
forward by the STIG recheck (site-automation), approved in AAP: Not a Finding (accepted) in V2R8, and Evaluate-STIG on
web01 on ... checked it against V2R8 - not against V2R9*. A fail is never carried, nor an Open rule, nor an earlier
review that does not count or says something else. Be clear what it means for an audit: the new revision's check was
not run - the comment says so on every review it writes. Turn it off again once Evaluate-STIG is updated.

The STIG recheck is **report only**:

- It never fails the job for open rules. A host it could not recheck (asset missing in STIG Manager or Evaluate-STIG missing) is a warning.
- Its report never says *no findings* over open rules, and job output says *REPORT ONLY*, never *HEALTHY*.
- **Tiles:** **Open findings** (fail now: fix or add to POA&M), **Status updates** (ready to update in STIG Manager), **Manual review**, **Held back: scan's STIG older** (update Evaluate-STIG), and **Not rechecked**.
- **Colour:** red when a CAT I rule is open, amber when another rule is open, and blue when only status updates remain.
- It leaves the drift report's history alone.
- The checklist stays on each host (`check_stig_dir/recheck/latest-checklist.cklb` or `latest-results.xml` on Linux; `win_check_stig_dir\recheck\<checklist>.cklb` on Windows). Unchecked rules are Not Reviewed in it, so check your collection's import options before importing it.
- This job never writes to STIG Manager; [workflow 37](#updating-stig-manager-with-an-approval) does, after an approval.

Then the **STIG drift report** checks every rule, as before, on its schedule: the recheck is for the rules you are
working on, the drift report for everything.

Setting it up: two templates like the drift reports, with the same credentials
([SETUP_AAP.md](SETUP_AAP.md#stig-recheck)) and `aap/extra_vars/stig_recheck.yml`, `win_stig_recheck.yml`;
`check_stig_stigman_api` is required (what to recheck comes from it). Run it on demand, or as the step after a
patch or fix job in a workflow. **Check** mode checks and sorts, and keeps nothing on the hosts.

## Updating STIG Manager, with an approval

Workflow 37 ([WORKFLOWS_AND_SCHEDULES.md](WORKFLOWS_AND_SCHEDULES.md#37-stig-manager-updated-with-an-approval)) does
the recheck's "update the review" for you, once a person approves it:

```workflow
[STIG recheck - check]
   |  Run on fail
   v
[Approval]
   |  Run on success
   v
[STIG Manager - update]
```

1. **The check** is the STIG recheck with `check_stig_update_workflow: true`. Its report starts with **Approve writes
   these reviews to STIG Manager**: each review, as STIG Manager has it now and as it will be written. It hands that
   list on to the next steps and fails on purpose (`NEEDS APPROVAL`). With nothing to write it stays green, and no
   approval is asked for.
2. **The approval**: open the check's report, then Approve or Deny.
3. **STIG Manager - update** (`playbooks/stigman_update.yml`) writes those reviews - and creates the new assets listed,
   with `check_stig_update_create_assets` (below) - and nothing else.

What it writes (`check_stig_update`):

| The recheck found | Written as | Detail | Comment |
|---|---|---|---|
| Fixed: Open, passes now | Not a Finding | what the scan found | the job's line, first (below) |
| Not Applicable now: Open | Not Applicable | what the scan found | the job's line, first |
| Answered: Not Reviewed, the scan passes it | Not a Finding | what the scan found | the job's line, first |
| Answered: Not Reviewed, the scan fails it | Open | what the scan found | the job's line, first |
| Still open: Open, the scan still fails it (1.69.1, *Refreshed*) | Open, again | this scan's finding text | the job's line, first: *... checked it again on web01 on 2026-11-17 - still Open.* |

**The comment (1.69.1).** Every review the update writes gets the job's line with today's date - *Set by the STIG
recheck (site-automation), approved in AAP: Evaluate-STIG checked it again on web01 on 2026-11-17 - Not a Finding.* -
so the comment and the detail are always of the same run. A person's comment is never lost:

- the review's comment has an earlier line of the job's: only that sentence is taken out, and everything else is kept
  below the new line exactly as written - a person's words on the same line or after a single line end too;
- the review has a person's comment only: the job's line goes first, theirs below it (one blank line);
- read again just before the write, so a comment added after the check is kept too;
- a person's text is never cut: when the job's line would make the comment longer than STIG Manager keeps (32767
  characters), the review is left as it is and listed (*protected: comment too long to add our line*).

**Refreshed - still open written again (1.69.1).** `check_stig_update_refresh: true` (the default) writes the rules
still open in the same approval: Open, this scan's detail, the status `check_stig_update_status` and the job's line with
today's date - the review shows when it was last checked. They are counted on their own in the plan ("*(3 refreshed:
still Open, a new date)*" in its title and in `NEEDS APPROVAL`). `check_stig_update_refresh: false` writes nothing for
them, as before 1.69.1. The site portal's one-rule recheck (workflows 46-48) refreshes too: a rule that still fails
after the fix is *still there* on its job page, and its review is written again under the same approval.

**Protected - never written (1.69.1).** Every writer of site-automation - this update (workflows 37, 46-48) and the
checklist import (workflow 40) - leaves these reviews as they are, and lists them under *Protected - left as they are*,
with the reason in each row (and a *Protected* tile):

| Protected | Why | Setting |
|---|---|---|
| attachments | evidence a person attached stays with its result | `check_stig_update_skip_attachments` (default `true`) |
| RA, Risk Acceptance, POAM, POA&M in its detail or comment | the admin closes or changes it, never the job | `stigman_protect_words` |
| Accepted | only when the setting says no | `check_stig_update_overwrite_accepted` (default `true`); the import: `stigman_ckl_import_overwrite_accepted` (default `false`) |

- **The words** are whole words or phrases, in any case: *RA* is not *RAID*, *grant*, *parameter* or *ORACLE*;
  *POA&M* is also *POA & M*; a word longer than two letters also with an *s* (*POA&Ms*). Also when the scan says the
  rule is fixed: the admin closes it. `stigman_protect_words: []` = none.
- **Checked twice:** by the check (the plan leaves them out) and by the update just before it writes - a word or an
  Accepted added after the check is caught too (state *protected*).
- **Over Accepted** (the setting `true`): written with `check_stig_update_status` (the import: `stigman_ckl_import_status`).

**Set by a person since our Open (1.69.1).** With refresh on, the recheck also reads the scan's answer for a review
the job last wrote Open (its line says so) that is now Not a Finding or Not Applicable - a person changed it after the
job. When the scan still says Open, the report lists it under *Set by a person since our last write - the scan still
says Open* (and a tile at the top), with the person's result and date and the job's last line. It is never written:
the person's answer stays. Check which is right - a false Open (the scan's check is wrong for this host: say so in
the review, or add the rule to `check_stig_ignore_rules`), or a finding set aside by mistake. When the scan agrees
with the person, nothing is said. Whatever the review's status - also one
that does not count (`check_stig_stigman_statuses`) - it is never taken for Not Reviewed, and the update checks it again
just before it writes.

- **Never written:** Still open with `check_stig_update_refresh: false`, Manual review, Held back (an answer to a rule
  that changed since the scan's STIG revision - above; unless carried forward), a review set by a person since our
  Open, the rules in `check_stig_ignore_rules`, and the protected reviews (above: attachments, RA / POA&M words,
  Accepted when the setting says no).
- **Status:** each review is written with the status `check_stig_update_status`. The default is `submitted`, which
  leaves Accept to your reviewers in STIG Manager. `accepted` works only if the collection allows Accept and the
  client's grant is Manage or higher.
- **Result engine:** set to the scanner, OpenSCAP or Evaluate-STIG, as STIG Manager shows it for an imported scan.
- **History:** STIG Manager keeps each review's history, so the earlier review stays there.

**How the update keeps your STIG Manager safe:**

- **Only the approved reviews.** Its only requests to STIG Manager are a GET of each review and one POST of an
  asset's reviews (`/collections/{id}/reviews/{asset}`) - and, for an approved new asset (below), a GET of the
  collection's assets and one `POST /assets`. It never changes a collection, user, grant or STIG, nor an asset that is
  there.
- **Only if nothing changed since.** Each review is read again first. If a person changed it after the check read it,
  it is left as it is, and the report says so (*changed since*).
- **Never a review with attachments.** When a person attached evidence to a review in STIG Manager (the paper clip in
  the review panel: a screenshot, a POA&M document), that review is left as it is - the evidence stays with the result
  it was attached for. STIG Manager keeps the attachments in the review's metadata (the key `artifacts`); the job reads
  only that key's list (`GET .../reviews/{asset}/{rule}/metadata/keys`), never the files. Twice:
  - **the check** leaves those reviews out of what it hands to the approval, and its report lists them (1.69.1) under
    *Protected - left as they are*, the files' names as the reason - to review by hand if the scan's result is right;
  - **the update** reads each review's attachments again just before writing, so one attached between the check and
    the approval is left too (*has attachments*).

  A review whose attachments cannot be read is left out as well. `check_stig_update_skip_attachments: false` writes
  them like the others. This is about attachments only: answer files change what Evaluate-STIG reports, not what is
  attached in STIG Manager.
- **Read back.** Each review is read again after it is written. If STIG Manager refused one (the collection requires
  a field, a grant is missing), the report says why and the job fails.
- **Check mode** (Job type **Check** on the update template) reads everything and writes nothing. It says what it would
  write.
- **Run twice**, it writes nothing the second time (*already so*).

### A host with no asset in STIG Manager (0.72.0)

Off by default. With `check_stig_update_create_assets: true` on workflow 37's check, and the host's collection set
(`check_stig_stigman_collection` - one setting in `all.yml` when every host is in one collection, or per group or
host), a Linux host that has no asset in its collection gets one, behind the same approval:

1. **The check** looks for the host's asset as always (by `check_stig_stigman_asset`, else the inventory name and its
   short name, by name or FQDN). Not in its collection:
   - an asset of the host's **in another collection** the client can read: **not created** - the host is listed as not
     rechecked (*... but web01 is in Lab: not created*); set its collection;
   - **nowhere**: the host is scanned **in full** (every rule of the STIG, at the collection's revision of it - or the
     newest STIG Manager has), and its report has **New in STIG Manager**: one row per host - the asset's name, FQDN,
     collection and STIG, and how many rules pass, fail, do not apply or need a person - and the rules it fails.
     **Approve** lists *NEW ASSET web01 (web01.example.mil) in RHEL Servers with RHEL_9_STIG V2R8 - then 312 review(s)
     ...*.
2. **STIG Manager - update**, after the approval: the collection's assets are read again - an asset of the host's
   made since the check is **left** (*there since the check*), nothing is written to it and the job fails (1.24.0); run
   the recheck again. One made by an earlier run of the same approved plan (its name in the plan's collection, the
   description the job gives it - a run that then failed) is used: its reviews are read again and written as below.
   Else the asset is created (`POST /assets`: the name, the FQDN, the STIG) and the scan's answers written as its
   reviews (Not a Finding, Open - with the job's comment - and Not Applicable; the status `check_stig_update_status`),
   then read back. Manual checks, held back and left out stay Not Reviewed.

**Its name:** `check_stig_stigman_asset` when set, else the short name (`web01`); the FQDN is the inventory name when it
has a dot. Look at the name in the report before you approve - the next recheck finds the asset by it.

**The grant:** creating an asset needs **Manage** in the collection - *Full* is refused (`HTTP 403`, proven on STIG
Manager 1.6.17). Give the update's client Manage in the collection where the assets go. The reports' read-only client
needs **Full** there (not Restricted): with Restricted it does not see the assets that are not assigned to it, and
would plan them again - the update then finds them and leaves them.

**The client that writes.** The update gets its own *STIG Manager API* credential:

- The reports keep their read-only client.
- Ask your Keycloak realm owner for a client with the client-credentials grant and the scope `stig-manager:collection`.
- In STIG Manager, give its service account a grant in each collection: **Restricted** with the assets it may write,
  or **Full**. **Manage** is needed for `accepted`, and to create assets (`check_stig_update_create_assets`).
- In AAP, create a *STIG Manager API* credential with that client, and attach it to *STIG Manager - update* only.
- Leave **Limit** empty and **Prompt on launch** for Limit **off** on *STIG Manager - update* (and on any hand-made template running `playbooks/stigman_update.yml`): if a Limit excluding `localhost` reaches the job, it stops immediately with **`SA-LIMIT-01`** instead of silently skipping both plays (see [SETUP_AAP.md](SETUP_AAP.md#if-something-goes-wrong)).

Tested end to end against STIG Manager 1.6.17 with its demo Keycloak (`tests/stig/run_stigman_real_test.sh`; since
0.72.0 also a new asset - not created when it is in another collection, created once, Full refused): a
collection that requires a detail always and a comment for findings, Accept for Manage, Open reviews with POA&M
comments.

### Checklists from files (0.75.0)

Checklists you have as files - VMware's InSpec checklists, which STIG Manager's own import rejects (their STIG id is the
profile's name), Evaluate-STIG's, a person's - go through the same approval and the same update: workflow 40,
[CKL_IMPORT.md](CKL_IMPORT.md).

### What the scorecard takes from this report (1.58.0)

The STIG compliance scorecard ([CKL_IMPORT.md](CKL_IMPORT.md#the-stig-compliance-scorecard-1580)) has a part *Fixed on
the host, still Open in STIG Manager*. It comes from here:

- *STIG drift report* and *Windows STIG drift report* keep those rows with their job, as the artifact `stig_fixed_open`:
  the host, its collection, the rule, its category, its title and the scan's time.
- Nothing else changes in these reports. Nothing is written to STIG Manager or to a host.
- The scorecard reads the newest job of each template named in `stigman_scorecard_drift_templates`, no older than
  `stigman_scorecard_drift_days` (14). It lists only the rules STIG Manager still has Open on that host.
- Templates with other names: put the names in `stigman_scorecard_drift_templates`.

## Settings

Every one is in `roles/check_stig/defaults/main.yml` and docs/VARIABLES_REFERENCE.md. The ones
you are most likely to set:

| Setting | Default | |
|---|---|---|
| `check_stig_stigman_api` | empty | STIG Manager's API; empty = compared with the host's earlier scans only |
| `check_stig_stigman_collection` | empty | the host's collection (per group or host) |
| `check_stig_stigman_asset` | the inventory name | the host's asset name, when it differs |
| `check_stig_scanner` | `openscap` | `evaluate_stig`: scan with Evaluate-STIG (above) |
| `check_stig_evaluate` | empty | Evaluate-STIG's folder on the host (or its script) |
| `check_stig_evaluate_select`, `_args`, `_read` | `{}`, `[]`, empty | `--SelectSTIG` per RHEL version; your own arguments; read its own checklists instead of running it |
| `check_stig_evaluate_answers` | empty | Linux: Evaluate-STIG's answer files from a Windows share (or a folder here), copied to each host for the run (above) |
| `check_stig_evaluate_rejected`, `_output` | `true`, `CKLB` | read a checklist its own schema check rejected; CKLB or CKL |
| `check_stig_profile` | `stig` | `stig_gui` for a host with a desktop, or a full profile id |
| `check_stig_tailoring` / `_src` | empty | your site's tailoring file (on the host / in your repository) |
| `check_stig_datastream` / `_src` | the host's SSG | another datastream - newer content, or a DISA SCAP benchmark |
| `check_stig_severity` | CAT I critical, II and III warning | the finding's severity by CAT |
| `check_stig_disagree_severity` | `none` | a rule STIG Manager has as Not a Finding that never passed on the host: `none` = report only, `low` = a Low finding (listed, never fails), or `warning` / `critical` |
| `check_stig_ignore_rules` | `[]` | rules OpenSCAP gets wrong at your site (SV-, V-, STIG id or SCAP check name): never a finding, listed as left out |
| `check_stig_stigman_statuses` | saved, submitted, accepted | the reviews that count as the checklist |
| `check_stig_rule_texts` | `true` | 1.73.0: each listed rule's check text and fix text (above); `false` = none |
| `check_stig_rule_texts_timeout` | `120` | seconds for all the texts' reads from STIG Manager together |
| `check_stig_dir`, `check_stig_keep` | `/var/lib/site-automation/stig`, 10 | where the scans are kept, and how many |
| `check_stig_recheck` | `[open, not_reviewed]` | the STIG recheck: what STIG Manager has for a rule it checks again |
| `check_stig_update_workflow` | `false` | `true` on workflow 37's check: what to write, handed on, `NEEDS APPROVAL` |
| `check_stig_update`, `check_stig_update_status` | `[fixed, now_na, answered]`, `submitted` | workflow 37: what is written, and with which status |
| `check_stig_update_create_assets` | `false` | workflow 37: a host with no asset gets one in `check_stig_stigman_collection`, once approved (the client needs Manage) |

## Updating Evaluate-STIG

The STIG jobs never install or update Evaluate-STIG. *Evaluate-STIG - update* (`playbooks/evaluate_stig_update.yml`)
does, on the RHEL hosts, from the zip you keep in your own repository - only where it is newer:
[EVALUATE_STIG_UPDATE.md](EVALUATE_STIG_UPDATE.md). After it, the recheck's *STIG (scan)* column should match STIG
Manager's revision and *Held back* drop to about 0; `check_stig_recheck_carry_forward` can then be off again.

## Not in this version

- The drift report and the recheck never write to STIG Manager. Workflow 37 writes the recheck's reviews after an
  approval (and creates a Linux host's missing asset, with `check_stig_update_create_assets`). Drift (a rule that passed
  and fails now) is not written yet. To import a whole scan, the results file is on the host.
- A Windows server with no asset is not created yet (its web site and database assets would be too): it is listed as
  not rechecked. Nor is a STIG assigned to an asset that is there without it (*does not have RHEL_9_STIG assigned*).
- Linux scans one STIG per host (its RHEL STIG); Windows every STIG Evaluate-STIG finds. The other STIGs
  Evaluate-STIG writes on Linux (Firefox, ...) are not compared yet.
- No remediation. A drifted rule's fix is in the HTML report; fixing it automatically, behind an
  approval, is a possible later step.
- In no health check shortcut (daily, weekly, all): a scan takes minutes. The health check runs it
  when asked by name (`health_checks: [stig]`); its own template is the usual way.
