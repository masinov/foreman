# A task merged by hand shows its merge, and who did it

- Date: 2026-12-03 (the owner)

FOR-178 and FOR-181 were merged into main by hand after an independent review,
because Foreman's own review step had failed, and then marked done with
`foreman task done --reason`. Seeing FOR-178's page (Review "Failed", Merge
approval and Merge "Not reached", status Done), the owner said:

> "it says the merge steps are not reached but flagged as "Done""

and then:

> "Yes, you should implement it. The merge step should be marked as done, and the author/responsible listed properly."

Claude's plan from this direction (2026-12-03, Claude's, not the
owner's words): a person records a hand merge with the commit it landed as;
Foreman checks the commit is on the default branch and holds the task
branch's head, records it as the task's merge with the person, and records the
merge approval as theirs; the Steps table shows Merge done with the commit and
the person in By, Merge approval approved by that person, and the steps that
ran keep their true results; the board and every place that shows a task's
merge or completion say who completed it and how.

Became task FOR-185. Led to: `docs/adr/ADR-0049-a-hand-merge-is-the-tasks-merge.md`.
