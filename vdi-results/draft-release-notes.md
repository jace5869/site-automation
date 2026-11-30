# Draft release notes

**Read this first.** There are no 1.147.0 notes to draft from. `origin/vdi-tasks` holds only `TASKS.md` (its one
mention of 1.147.0 is the sentence in this task), and `origin/main` has nothing above the released 1.146.1 section.
So the list below is what changed in **1.146.1**, already released on 2026-11-30. If 1.147.0 work exists somewhere
I cannot see, this draft does not cover it. ?

## Changes in 1.146.1 (two fixes, no new features)

- Fixed: the answer-key job stopped with a templating error when the AI assistant was switched off. It now runs. ?
- The same fault was corrected everywhere it could occur, not only where it was reported. ?
- Fixed: a report email failed to send when one grouped item had no reference code. Such items now send. ?
- Nothing to set up. No setting, variable or template of yours changes, and no action is needed after upgrading.
- Two automated tests were added so neither fault can return unnoticed.
- The version stamp printed on the guide PDFs moved to 1.146.1.

## Notes for the director

- Every line above is marked "?" where I inferred the operator-visible effect from a developer-facing entry rather
  than from a reproduction. The two faults and the "nothing to set up" line come straight from the changelog; the
  wording of what an operator would have seen is my paraphrase.
- The second line ("everywhere it could occur") is the weakest claim. The changelog says the fix covered all 25
  places of that kind. I checked and found 27 such places, two of which were left alone because they end
  differently and are not the same fault. If you want the line to be exact, say "in the 25 places with that
  pattern" instead of "everywhere". ?
- One operator-visible detail is NOT in the changelog and may deserve a line: in three of the report looks a missing
  reference code now renders an empty code box, where a fourth look omits the box instead. Nothing fails, but the
  looks disagree. I have not included it above because I cannot tell whether that is intended. ?
- I have left out all file names, template names, variable names and internal job names, as asked. If you want the
  technical detail for an engineering audience, the released changelog entry already carries it in full.
- No site, host or organisation name appears in this draft, so nothing needs redacting before it goes out.

## What I could not check

- Whether anything else is queued for 1.147.0. ?
- Whether the two fixes were verified on a real run. I could not run the test suite: this machine has no Python
  interpreter, so I have no pass/fail evidence of my own for either fix. ?
