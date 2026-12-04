# Closing a task whose work was finished outside the engine

A task whose work was finished outside the engine is closed with
`foreman task done <id> --reason ...` (Mark done in the task's More menu).
`foreman task reopen` undoes it. FOR-38 was closed that way. Moved from
`docs/STATUS.md` on 2026-11-26.

## A task merged by hand

When a person merged the task's branch into the default branch themselves
(Foreman's review failed and a person reviewed it, say), they close it with
the commit they merged it as:

    foreman task done FOR-178 --merged b8c0097 --reason "Merged by hand after an independent review."

Foreman checks that the commit is on the default branch, holds the head of
the task's branch and is the commit that brought it in (not a later one), and
refuses otherwise. It records the person's approval at
the merge-approval gate and the merge itself as the task's merge, both named
for the person (`docs/adr/ADR-0049-a-hand-merge-is-the-tasks-merge.md`). The task
page's Steps table then reads Merge "Merged by hand as b8c0097" and Merge
approval "Approved", by the person; the sprint's list reads "Done · merged by
hand". The steps that ran keep their own results: a review that failed still
reads "Failed".

A task closed with `--reason` alone before its merge could be recorded gets
its merge with the same command: the merge and the approval are added, and the
close keeps its time, person and reason. The command names the person running
it (the OS user), so run it as the person who merged.

The dashboard's Mark done does not take a commit yet.
