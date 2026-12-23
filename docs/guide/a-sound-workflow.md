# A sound workflow

A workflow is refused before it is loaded or saved unless a task can get
through it properly (ADR-0027, amended by ADR-0053 decision 4). The check is
`WorkflowDefinition._soundness_errors` in `foreman/definitions/workflows.py`,
run by `validate` for a TOML file, the dashboard's Settings and
`foreman workflow set` alike. Each refusal names the step and the path that
break the rule. The manual's section 8 ("A sound workflow", "A workflow
without a merge step") is the reference; this topic is what each refusal
means and what to change.

## The rules

1. **The first step can start a task.** It is not the merge step or the step
   that marks the task done. Refusal: "A task starts at the first step, 'x',
   and that step is the merge ...". Put an agent step (or a `_builtin:route`)
   first.
2. **Every step is reached.** Refusal: "Step 'x' is never reached: no step
   leads to it." Add a transition to it, or remove it.
3. **The end can be reached from every step.** A `_builtin:mark_done` step
   exists, and every reached step has a path to it. Refusals: "No step marks
   the task done ...", "From step 'x' a task can never reach the end." An
   outcome with no transition is allowed: it stops the task for a person.
4. **With a merge step, the end only through a successful merge.** Refusal:
   "A task can reach 'done' without a successful merge (a -> b -> done)".
   Route the path through the merge step, or, if the workflow is not meant to
   merge, remove its merge step (below).
5. **With a merge step, a merge only after the tests passed since the last
   change.** A step "may have changed the code" when an agent runs it and it
   does not end in a decision (a developer, not a reviewer). Refusal: "A task
   can reach the merge step 'm' from 'x' without the tests passing in between
   (x -> m)." Put a `_builtin:run_tests` step on the path, its `success`
   leading on.

6. **A merge that needs an approval has a gate that gives it.** When the merge
   step's `requires` names `merge_approved`, a `_builtin:human_gate` step's
   `completion:approve` leads to the merge directly or through built-in steps
   alone (`WorkflowDefinition.unapproved_merge_errors`). Refusal: "step 'merge':
   requires names 'merge_approved', and no gate gives that approval: a human
   gate (_builtin:human_gate) is missing between 'review' and 'merge' ...". Put
   the gate there, or take `merge_approved` out of `requires`. A gate followed
   by an agent's step does not count, and the refusal names it. Stored text and
   a task's pinned workflow still load, as with a `requires` without the tests;
   no task starts with such a workflow.

## What is only warned about

`WorkflowDefinition.warnings` refuses nothing. It is shown by `foreman workflow
set` and `show` (on standard error), in the API's `warnings` of a workflow, on
the dashboard's workflow settings and in the editor.

- **A test step before the merge has no route for a conflict.** "Step 'test'
  (_builtin:run_tests) has no route for a conflict: ...". The tests run on the
  branch as it is and the merge step meets the conflict (FOR-322). Add a
  `completion:conflict` transition to the step that reconciles the branch.

## Which step is the merge step

The step whose role is `_builtin:merge`, whatever its id
(`WorkflowDefinition.has_merge_step`). A `_builtin:merge` step called `land`
is held to rules 4 and 5; a reviewer step called `merge` is not a merge step.

## A workflow without a merge step

Sound when rules 1 to 3 hold; rules 4 and 5 do not apply. Its tasks end
without a merge: done, no merge recorded, the merge's guard not asked, the
worktree removed, the branch kept, and an `engine.task_ended_without_merge`
event recorded. `foreman task show` prints "Finished: ended without a
merge ...", the API and the sprint's board give `finished.how =
"ended_without_merge"`. Use one for work whose product is a report, a
measurement or a branch for a person to read, not a change to land. To land
such a branch later, file a task that depends on it.

The mark-done step asks the task's own workflow, the one it started with:
changing the project's workflow later does not turn a task that started with
a merge step into one that ends without it.

## What protects the default branch

Unchanged: nothing reaches the default branch except through a merge step,
or the commits the engine writes by rule (an ADR's number, the generated
copies, a checkpoint). A task of a workflow without a merge step writes
nothing there (`tests/test_workflow_without_merge.py`).

## Tests

`tests/test_workflows_that_cannot_finish.py` has rule 6 and the warning.
`tests/test_workflows.py` (`SoundnessTests`) has a case for each other rule, both
ways for a workflow with and without a merge step;
`tests/test_workflow_without_merge.py` runs a task through one end to end.
