# VDI tasks (read-only checks; no design, no repo changes)

Rules for every task:
- Public repo: placeholders only in what you write (SITEA, corp.example.mil, 192.0.2.x). Never a real name, host, IP or org.
- Do NOT change repo files. Do NOT design anything. Plain text lists, max 60 lines per file, worst first.
- Work on the newest tag: git fetch --tags; git checkout <newest v1.x tag>.
- Do the FIRST task below whose status is OPEN and whose id has no branch vdi-done-<id> on origin yet
  (git ls-remote --heads origin "vdi-done-*").
- When done: git checkout -b vdi-done-<id> origin/main; put your files in vdi-results/; write vdi-results/DONE.txt
  ("task <id>: done" or "not done - why"); git add vdi-results; git commit -m "VDI <id>"; git push origin vdi-done-<id>.
  Never push main or vdi-tasks. Then do the next OPEN task the same way.

## T-1129c DONE - STIG answer files: how each job reads them
List every playbook/role that reads check_stig_evaluate_answers or win_check_stig_evaluate_answers (file:line), which
AAP credential kind each needs (search aap_templates catalog: windows_share, machine ...), and which templates in the
catalog run those playbooks WITHOUT that credential kind listed. Output vdi-results/answers.txt.

## T-1129d DONE - Windows templates missing
For every Linux job template in the catalog whose playbook also supports Windows hosts (look for win_ / WinRM / ansible_connection
winrm handling in the role), say whether a "- Windows" template exists for it. List the missing ones. Output vdi-results/windows.txt.

## T-1129e DONE - settings that must be single-quoted
In docs/*.md and playbooks/group_vars/all.yml examples, list every example value containing a backslash (DOMAIN\Group, \\server\share)
that is written in DOUBLE quotes or unquoted (YAML breaks on \U, \x ...). file:line + the line. Output vdi-results/quotes.txt.

## T-1129f DONE - template names in docs that do not exist
List every AAP template or workflow name written in docs/*.md, README.md and guides' builders (docs/pdf/build_*.py) in bold or
quotes (e.g. **AAP - backup**, "Site portal - deploy") that is NOT a name in the template catalog (aap/job_templates.yml,
roles/aap_templates, roles/site_portal_stack/files/workflows.yml). file:line + the name + the closest real name. Output vdi-results/names.txt.

## T-1129g DONE - "See docs/...#code" links resolve
For every message in roles/ plugins/ scripts/ that contains "See docs/<file>.md#<anchor>", check the file exists and has a
heading or anchor for <anchor> (GitHub style: lower case, spaces -> -). List the ones that do not resolve. Output vdi-results/see-links.txt.

## T-1129h DONE - settings in all.yml examples that no role reads
List every key shown (commented or not) in playbooks/group_vars/all.yml that no file under roles/ plugins/ playbooks/ reads
(grep for the key name). Output vdi-results/unused.txt.

## T-1129i DONE - SA codes with no troubleshooting entry
List every SA-<AREA>-nn code written in roles/ plugins/ scripts/ (grep -rhoE 'SA-[A-Z]+-[0-9]+' ) that does not appear in docs/TROUBLESHOOTING.md or any docs/*.md heading/anchor for that code. file:line + the code. Output vdi-results/codes-no-doc.txt.

## T-1129j DONE - broken links in docs
For every relative markdown link [text](path) in docs/*.md and README.md, check the target file exists. List the broken ones with file:line and the target. Output vdi-results/broken-links.txt.

## T-1129k DONE - coded errors with no Cause line
For every SA-<AREA>-nn code in roles/ and plugins/ message text, check the same message also contains "Cause:". List the codes without it with file:line. Output vdi-results/no-cause.txt.

## T-1129l DONE - report rules R1-R9 vs tests
Read docs/REPORT_RULES.md. For each rule R1 to R9, name the test file and test function that enforces it (grep tests/). Mark a rule NOT ENFORCED if no test checks it. Output vdi-results/report-rules-coverage.txt (one line per rule: rule | test file::function | ENFORCED or NOT ENFORCED).

## T-1129m DONE - portal settings with no doc
Every key set in roles/site_portal_stack/defaults/main.yml (lines starting portal_). For each, check whether the key appears in docs/SITE_PORTAL.md or docs/VARIABLES_REFERENCE.md. List the keys in neither. Output vdi-results/portal-keys-undocumented.txt.

## T-1129n DONE - changelog vs changed files
For each tag v1.144.0, v1.145.0 and v1.146.0: list the files changed from the previous tag (git diff --name-only prev..tag, skip tests/ and docs/pdf/). For each changed file under roles/ or playbooks/, check the CHANGELOG.md section for that version mentions the file name or its directory. List the files not mentioned. Output vdi-results/changelog-gaps.txt.

## T-1129o DONE - templates without descriptions
In aap/job_templates.yml (and roles/aap_templates if it holds templates), list each job template whose description lacks any of these labels: Does, Targets, Produces, Supports, Contact. Output vdi-results/template-descriptions-missing.txt.

## T-1129p NOT DONE (VDI says 4 rule ids missing; disputed by director, see vdi-done-T-1129p) - what the site must decide for five STIG answer keys
For these RHEL rules: V-230484, V-244521, V-258155, V-258047, V-257778. Read the "Not drafted" messages for them in
plugins/filter/stig_answer_filters.py and the answer_keys_values section of docs/STIG_ANSWER_KEYS.md. For each rule write
4 lines: (1) the rule in one plain sentence, (2) the exact answer_keys_values key the code asks for, (3) the value format it
expects, (4) what the site must decide (a value only the site knows). Do NOT invent a site value. Output
vdi-results/site-decisions.txt (max 60 lines).

## T-1129q NOT DONE (rel-1461 branch was not on origin; release is v1.146.1 now) - review the 1.146.1 hotfix diff (read-only)
Check out origin/v1.146.1 is not ready yet, so review the branch rel-1461 diff from origin/main: git fetch origin rel-1461 and git diff origin/main origin/rel-1461 (if the branch is not on origin, say so and stop). For each changed file: does the change only add a safe read (default or get) or a to_json/from_json round trip? Name any change that does more. Output vdi-results/hotfix-1461-review.txt (max 60 lines, worst first).

## T-1129r DONE - template descriptions that promise what the code does not
For every job template in aap/job_templates.yml with a description: the "Does" text names what it does. For 15 templates you pick (spread across backup, STIG, fapolicyd, ACT, site portal), find the playbook it runs and check the "Does" claim against that playbook's tasks (grep the task names). List each template whose Does text names an action no task performs. Output vdi-results/does-vs-code.txt (max 60 lines).

## T-1129s DONE - CHANGELOG entries without a matching release tag
For every version heading in CHANGELOG.md, check a tag vX.Y.Z exists (git tag -l). List the versions with a heading but no tag, and tags with no heading. Output vdi-results/changelog-tags.txt.

## T-1129t DONE - every answer_keys_values key read vs documented
Find every key the code reads from answer_keys_values (grep values.get and _need and the names in plugins/filter/stig_answer_filters.py). For each: is it in docs/STIG_ANSWER_KEYS.md and docs/VARIABLES_REFERENCE.md? List the ones missing from either doc, and list the documented keys no code reads. Output vdi-results/answer-keys-docs.txt.

## T-1129u DONE - secrets and private-looking strings in committed files
Scan all tracked files (git ls-files) for these patterns only: a literal password= or secret= with a value that is not a Jinja expression or a placeholder; a 10-digit number that looks like a card EDIPI; a RFC 1918 IP that is not 192.0.2.x or 10.0.2.x as an example. List file:line and the matching text (mask all but the first 3 chars). Do not change anything. Output vdi-results/secret-scan.txt.

## T-1129v DONE - portal pages that list a Share button with no visible cue
In roles/site_portal_stack/files/static/*.js, find every element created with a click handler that has no visible label or icon text (empty textContent, icon-only). List file:line and the handler name. Output vdi-results/unlabeled-buttons.txt (max 60 lines).

## T-1129p2 DONE - recheck of T-1129p (the earlier answer said 4 rules are missing)
The earlier result said V-230484, V-258155, V-258047 and V-257778 appear nowhere in the repo. That is disputed. Search plugins/filter/stig_answer_filters.py and roles/check_stig for each rule id AND for its V-number without the id prefix (grep -rn "V-230484\|230484"). For each rule say: found (file:line) or not found. For each found rule, quote the message text it produces. Output vdi-results/site-decisions-recheck.txt (max 60 lines).

## T-1129q2 DONE - review the released 1.146.1 tag
The rel-1461 branch is not needed. Review git diff v1.146.0 v1.146.1 (run git fetch --tags first). For each changed file: is the change only a safe read (default or get), a to_json/from_json round trip, or a CHANGELOG line? Name any change that does more. Output vdi-results/release-1461-review.txt (max 60 lines, worst first).

## T-1129w DONE - playbooks with no job template
List every file in playbooks/*.yml that no entry in aap/job_templates.yml and no workflow in roles/site_portal_stack/files/workflows.yml uses (grep the file name). Skip playbooks named *_check, *_plan or *_gate if they are helpers used by another playbook (grep for include or import). Output vdi-results/unused-playbooks.txt.

## T-1129x DONE - extra-var files with keys no playbook reads
For each file in aap/extra_vars/*.yml, list each top-level key. Check whether its playbook (same name in playbooks/) or the role it calls reads that key (grep the key name). List keys read by nothing. Output vdi-results/extra-var-unread.txt (max 60 lines).

## T-1129y DONE - README links and anchors
For every link in README.md that points to docs/*.md#anchor, check the file exists and has a heading that makes that anchor (GitHub style: lower case, spaces to hyphens, punctuation removed). List the ones that do not resolve. Output vdi-results/readme-links.txt.

## T-1129z DONE - CHANGELOG bullets that name a file
For the sections 1.146.0 and 1.146.1 of CHANGELOG.md, find each file path named in a bullet (for example roles/x/y.yml or plugins/filter/z.py). Check the file exists at tag v1.146.1. List the paths that do not exist. Output vdi-results/changelog-paths.txt.

## T-1129aa DONE - TODO, FIXME and XXX markers
Find every TODO, FIXME and XXX in roles/, plugins/, playbooks/ and scripts/ (git grep -n). Group them by file, count each, and list the first line of each marker with file:line. Output vdi-results/markers.txt (max 60 lines).

## T-1129ab DONE - troubleshooting codes with no code behind them
For every SA-<AREA>-nn code heading in docs/TROUBLESHOOTING.md (or the file that lists codes), check the code is written somewhere in roles/ plugins/ scripts/. List the codes in docs but not in code. Output vdi-results/doc-codes-not-in-code.txt.

## T-1129ac OPEN - test run on the released tag (report only, no fixes)
git fetch --tags; git checkout v1.146.1 in a fresh clone. Run each tests/test_*.py one at a time with the Python you have, with a 600 second timeout each. Do not fix anything, do not install packages into the repo. Record for each file: PASS, FAIL, or SKIP (say why, for example a missing module). Output vdi-results/test-run.txt (one line per file, then a count line). This is a test-style pass: report only.

## T-1129ad OPEN - proposed patches for the broken links and paths (not applied)
Take the broken links from T-1129j (vdi-results/broken-links.txt on vdi-done-T-1129j) and the missing CHANGELOG paths from T-1129z (on vdi-done-T-1129z). For each one where the correct target is obvious (a file renamed in the same tree), write a unified diff to vdi-results/patches/<id>.diff. Do not edit repo files on your branch: write the diff files only. For each item where the target is not obvious, write it to vdi-results/patches/NOT-OBVIOUS.txt instead. Max 60 lines per file.

## T-1129ae OPEN - guide text that names an old version
Look at docs/pdf/build_*.py and docs/*.md. Find each place a version number appears in text that says "current" or "latest" (for example "latest is 1.14"). Compare to v1.146.1. List lines that name a version older than 1.146.1 with the words current, latest or now. Output vdi-results/stale-version-text.txt.

## T-1129af OPEN - proposed patches for stale version text (writes diffs only)
Take the findings of T-1129ae (vdi-done-T-1129ae, vdi-results/stale-version-text.txt). For each line where the fix is plain (the current version is 1.146.1), write a unified diff to vdi-results/patches/stale-<n>.diff. Do not edit files on your branch except under vdi-results/. Output vdi-results/patches/INDEX.txt listing each diff and its file:line. Max 60 lines.

## T-1129ag OPEN - draft release notes for the next release (writes a draft only)
Read the top section of CHANGELOG.md on origin/main (the released 1.146.1 section) and the 1.147.0 notes if any exist on origin/vdi-tasks. Write vdi-results/draft-release-notes.md: a plain list of what changed, one line per change, placeholders only, no internal names. Mark anything you are not sure of with "?" . The director edits it. Max 60 lines.

## T-1129ah OPEN - proposed regression tests for the link and path checks (writes files only)
Write vdi-results/proposed-tests/test_links_exist.py: a standalone unittest that checks every relative markdown link in docs/*.md and README.md points to an existing file (use the same logic as T-1129j). Do not add it to tests/ on your branch. Run it once against origin/main with python3 and record PASS/FAIL in vdi-results/proposed-tests/RESULT.txt. Max 60 lines.

## T-1129ai OPEN - playbooks without a "Does" header
For each file in playbooks/*.yml, check the first 15 lines for a comment line that says what the playbook does. List the files with no such comment. Output vdi-results/playbook-headers.txt.

## T-1129aj OPEN - roles without defaults documented
For each directory in roles/ that has defaults/main.yml, list each variable in it that is not mentioned in docs/VARIABLES_REFERENCE.md. Count per role and list the roles with more than 5 undocumented variables. Output vdi-results/roles-undocumented.txt (max 60 lines).

## T-1129ak OPEN - job templates vs docs/JOB_TEMPLATES.md
For each job template name in aap/job_templates.yml, check it appears in docs/JOB_TEMPLATES.md with the same playbook file name. List the templates missing from the doc, and the doc rows whose playbook differs from aap/job_templates.yml. Output vdi-results/template-doc-diff.txt.

## T-1129al OPEN - workflow steps naming a missing template
For each workflow in roles/site_portal_stack/files/workflows.yml, check every step template name exists in aap/job_templates.yml. List each step name that does not match exactly. Output vdi-results/workflow-steps-missing.txt.

## T-1129am OPEN - test the site-code rule against real-looking names (read-only)
The site code is characters 3 to 6 of a node name (enclave, environment, then code: nait03ntw -> it03, npms01ssn -> ms01, ntms01ib -> ms01, ndms01 -> ms01). Check every node or host name in tests/fixtures/ and tests/*.py that contains a site-looking token. For each name, say whether characters 3 to 6 match [a-z]{2}[0-9]{2}. List the names that do not match, with file:line. Output vdi-results/sitecode-fixtures.txt (max 60 lines).

## T-1129an OPEN - every place that reads a site from a name
Find every place in roles/ plugins/ scripts/ and the site_portal_stack files that derives a site from a node or host name (grep for regex, slicing like [2:6] or [:5], "site" parsing). For each: file:line, the rule it applies, and whether it matches characters 3 to 6. Output vdi-results/site-from-name.txt. Read only.

## T-1129ao OPEN - site map keys in docs and examples
Find every portal_site_map_coords example in docs/, roles/ and playbooks/ and every key in it. List keys that have angle brackets, the word "site", or a space, with file:line. Output vdi-results/sitemap-keys.txt.

## T-1129ap OPEN - proposed test cases for the site-code rule (writes a file only)
Write vdi-results/proposed-tests/test_sitecode_rule.py: a standalone unittest with the rule "site code = characters 3 to 6". Cases: nait03ntw -> it03, nade02ntw -> de02, npms01ssn -> ms01, ntms01ib -> ms01, ndms01 -> ms01, short name x -> none, name with no digits -> none. Run it with python3 and write vdi-results/proposed-tests/RESULT.txt. Do not add it to tests/. Max 60 lines.

## T-1129aq OPEN - SolarWinds group prefixes and where each is read
Find every SolarWinds group name pattern in code and docs: svc_, loc_, os_, MAPS-, and any others (grep for "_\*" and "group:"). For each: file:line, what it decides, and the docs line that describes it. Output vdi-results/swgroup-prefixes.txt (max 60 lines).

## T-1129ar OPEN - docs that still say services come from SolarWinds groups
Search docs/ and the wall help text in roles/site_portal_stack/files/static/ for text that says services come from SolarWinds groups (svc_ or "service group"). List file:line and the sentence. Output vdi-results/docs-services-source.txt. Read only.

## T-1129as OPEN - AAP backup and bundle templates that need a target variable
Read aap/job_templates.yml for the AAP - backup, AAP - bundle for air-gap, and AAP - backup and bundle templates. For each, check the playbook's first play uses hosts: "{{ target | default('aap_hosts') }}" (grep the playbook). List each template whose playbook has that line and whether its template Variables section (aap/extra_vars/) sets target. Output vdi-results/target-vars.txt. Read only.

## T-1129at OPEN - settings in all.yml that the backup role never reads
Find every aap_backup_* and aap_installer_* key the backup playbooks and roles/aap_backup read (grep). List each key the docs (docs/AAP_BACKUP.md, docs/AAP_BACKUP_RESTORE_RUNBOOK.md) mention that no code reads, and each key the code reads that the docs do not mention. Output vdi-results/aap-backup-keys.txt. Read only.

## T-1129au OPEN - duplicate keys in the example all.yml
In playbooks/group_vars/all.yml (and any example all.yml under docs/ or aap/), find every top-level key that appears more than once. Output vdi-results/duplicate-keys.txt with file:line of each copy. Read only. Do not change the file.
