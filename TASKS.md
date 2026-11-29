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

## T-1129c OPEN - STIG answer files: how each job reads them
List every playbook/role that reads check_stig_evaluate_answers or win_check_stig_evaluate_answers (file:line), which
AAP credential kind each needs (search aap_templates catalog: windows_share, machine ...), and which templates in the
catalog run those playbooks WITHOUT that credential kind listed. Output vdi-results/answers.txt.

## T-1129d OPEN - Windows templates missing
For every Linux job template in the catalog whose playbook also supports Windows hosts (look for win_ / WinRM / ansible_connection
winrm handling in the role), say whether a "- Windows" template exists for it. List the missing ones. Output vdi-results/windows.txt.

## T-1129e OPEN - settings that must be single-quoted
In docs/*.md and playbooks/group_vars/all.yml examples, list every example value containing a backslash (DOMAIN\Group, \\server\share)
that is written in DOUBLE quotes or unquoted (YAML breaks on \U, \x ...). file:line + the line. Output vdi-results/quotes.txt.
