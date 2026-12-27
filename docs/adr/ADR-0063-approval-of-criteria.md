# ADR-0063: An Approval Holds Only For The Acceptance Criteria It Judged

- Status: accepted (the owner agreed on 2026-12-27 that an approval is of the
  commit and of the criteria; how it is built is the developer's, FOR-395)
- Date: 2026-12-27
- Amends: ADR-0018 (decision 2, what an approval is tied to)
- Builds on: ADR-0026 (the `updated` route out of the merge), ADR-0053
  (facts, declared requirements, pass-overs)

## Context

An approval went stale when the branch moved and not when somebody changed the
task's acceptance criteria, so a task could merge on an approval of criteria
nobody had reviewed. It is rare (12 tasks were edited after they had started)
and nothing showed it. See section 3 of
`docs/proposals/2026-12-27-what-a-passing-result-is-worth.md`.

## Decision

1. **The verdict records the criteria it judged**: `review.verdict` carries
   `criteria`, a digest and the text. They are the ones the review's step had
   when it started, not those of the task when the verdict comes back. A
   review whose session is resumed with the answer to a question is always
   given the criteria as they are then, and judges those. The
   text is kept beside the digest because the next reviewer is shown what
   changed, and events and prompts are pruned while facts are not.
2. **The merge compares them** with the task's criteria read from the database
   at that moment, for `code_review` and `security_review` alike. Blank lines
   and trailing white space are no change. A difference is a check with a
   name of its own, `criteria_changed`. It is not a part of `proof`: a person
   who passed over tests with uncommitted changes did not pass over this.
3. **The task goes back by the route `updated`**, the one a branch brought up to
   date takes: merge, test, review in every shipped workflow. No route and no
   outcome is new, so a project's own copy, and a task pinned to an older one,
   needs no change.
4. **A workflow without that route** keeps the task at its merge, blocked, with
   the command that moves it to its review and the transition to add. Unblock
   tries the merge again rather than starting at development.
5. **The reviewer is shown the change**, as a section after the role's template,
   so a project's own copy of a role gets it too.
6. **A pass-over of `criteria_changed` is of the criteria it was given for**, by
   digest, as well as of the commit. A later change of them needs a new one.
7. **A verdict that names no criteria** was recorded before this and is taken at
   face value, as decision 7 of ADR-0018 does for a review without a commit.

## Considered

- **A new outcome with a route straight to the review.** It saves one test run.
  Every stored workflow would lack it, so the fallback to `updated` would have
  to exist anyway and would be what most projects used.
- **The engine putting the task at its review step with no route.** It works for
  every workflow, but the task would then move where its workflow does not say
  it can, and which step comes first would be the engine's guess.

## Consequences

- One more test run for each such task. If those tests fail, the task goes to
  development, as it does after a branch was brought up to date.
- A person who approves merges is asked again after the new review.
- A change of the title or the description is not looked at.
- With `completion_guard_enabled` off nothing is compared, as for the commit.
