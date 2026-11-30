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

## T-1129f OPEN - template names in docs that do not exist
List every AAP template or workflow name written in docs/*.md, README.md and guides' builders (docs/pdf/build_*.py) in bold or
quotes (e.g. **AAP - backup**, "Site portal - deploy") that is NOT a name in the template catalog (aap/job_templates.yml,
roles/aap_templates, roles/site_portal_stack/files/workflows.yml). file:line + the name + the closest real name. Output vdi-results/names.txt.

## T-1129g OPEN - "See docs/...#code" links resolve
For every message in roles/ plugins/ scripts/ that contains "See docs/<file>.md#<anchor>", check the file exists and has a
heading or anchor for <anchor> (GitHub style: lower case, spaces -> -). List the ones that do not resolve. Output vdi-results/see-links.txt.

## T-1129h OPEN - settings in all.yml examples that no role reads
List every key shown (commented or not) in playbooks/group_vars/all.yml that no file under roles/ plugins/ playbooks/ reads
(grep for the key name). Output vdi-results/unused.txt.

## T-1129i OPEN - SA codes with no troubleshooting entry
List every SA-<AREA>-nn code written in roles/ plugins/ scripts/ (grep -rhoE 'SA-[A-Z]+-[0-9]+' ) that does not appear in docs/TROUBLESHOOTING.md or any docs/*.md heading/anchor for that code. file:line + the code. Output vdi-results/codes-no-doc.txt.

## T-1129j OPEN - broken links in docs
For every relative markdown link [text](path) in docs/*.md and README.md, check the target file exists. List the broken ones with file:line and the target. Output vdi-results/broken-links.txt.

## T-1129k OPEN - coded errors with no Cause line
For every SA-<AREA>-nn code in roles/ and plugins/ message text, check the same message also contains "Cause:". List the codes without it with file:line. Output vdi-results/no-cause.txt.
