# An outside review of the workflow design

- Date: 2026-12-08
- By: Gemini 4 Neon (high), run through the `agy` command line on a read-only copy of this repository at `main`, asked by Claude for the owner ("I think it may be useful to have some external perspective").
- What it was given: a description of Foreman, where to read, the five principles as they stood, the research review, and nine questions. It was asked to disagree.
- What became of it: `docs/adr/ADR-0053-workflows-on-record.md`. Claude checked its main claims about the code by reading; they held. Its text is below as it wrote it, with links turned into paths.
- The `handoff/` files it names were the request it was given and the research review; the research review is `docs/proposals/2026-12-07-workflow-structure-research.md`, and the requests are not kept.


## Verdict

The instincts behind this proposal—**moving authority from agent prose to engine-recorded facts, unifying transitions, refusing to reopen finished tasks, and keeping search algorithms out of the core engine**—are directionally right.

**The design as formulated is not ready to build.** It has two structural flaws:

1. **The five principles still smuggle git-centric coding assumptions into what is meant to be a general engine, and three of them hide real contradictions.** Principle 1 conflates a cyclic single-cursor state machine (a task) with a dynamic concurrent dependency DAG (a sprint). Principle 3 binds every fact to a git commit and restricts gates to "engine-sourced only" in a way that fails even for Foreman’s own code reviews, let alone design, docs, and ML training. Principle 4 ("changes repo = task, checks/acts = step") is already contradicted by Foreman’s own `planner`, `merge`, and checkpoint steps and breaks on GitOps, migrations, and research runs.
2. **The codebase is already exhibiting the exact "breadcrumb addition" accretion the owner wants to stop—and actively works against these principles.** Before building sprint workflows, overrides, and command steps on top of the current engine, you need a deliberate consolidation pass: decoupling `runs`/`events` from `task_id NOT NULL`, removing hard-coded git/merge/test laws from workflow validation, fixing the `unblock_task` / `WorkflowRunnerBase` sprawl, and closing a real evidence gap in `verdict.py` (which checks command *strings* without checking *exit codes*). Otherwise these five principles will land as a fourth abstraction layer bolted onto three unretired ones.

Below are the findings in order of importance, addressing all nine questions from `handoff/HANDOFF.md`.

---

## 1. The Codebase First: Where It Already Fights This Design (and What to Fix Before Building)

*(Addresses Question 8)*

Reading the implementation reveals that the biggest risk is not choosing the wrong future feature—it is stacking sprint workflows and overrides onto an engine whose core abstractions are currently welded to single-branch coding tasks and patched with special cases.

### Where the code actively works against the proposal

1. **Runs and worker steps cannot exist without a task.**
   In `foreman/store/postgres_migrations.py`, `runs.task_id` is `TEXT NOT NULL REFERENCES tasks(id)`. The same `NOT NULL` task FK appears on `worker_steps` (`foreman/store/postgres_migrations.py`) and `gateway_usage` (`foreman/store/postgres_migrations.py`), and `events` enforces `CHECK ((run_id IS NULL) = (task_id IS NULL))` and `CHECK (run_id IS NULL OR sprint_id IS NULL)` (`foreman/store/postgres_migrations.py`). A sprint step cannot have a `Run`, run on a worker, emit run-scoped events, or record gateway token usage without changing this schema. (This is the same constraint that already forced `docs/adr/ADR-0045-findings-and-the-escape-log.md` §7’s triage agent onto a parked spike.)

2. **Git-branch, test, and merge assumptions are hard-coded as universal engine laws.**
   - `foreman/definitions/workflows.py` (`WorkflowDefinition._soundness_errors`) refuses *any* workflow that does not end in `_builtin:mark_done`, refuses *any* path to `mark_done` that does not pass through `_builtin:merge`, and refuses *any* path from a non-decision agent step to `_builtin:merge` that does not pass through `_builtin:run_tests`. That makes non-merging tasks (`agts` candidates, research spikes, audits), docs-only workflows, and workflows using a general command step instead of `_builtin:run_tests` **invalid by construction**.
   - `foreman/engine/orchestrator/tasks.py` unconditionally creates a git branch and worktree for every task before entering the workflow.
   - `foreman/engine/builtins/done.py` and `foreman/engine/builtins/merge.py` hard-code a merge requirement (`run.workflow_step == "merge"` by literal step ID!).
   - `foreman/engine/builtins/completion.py` hard-codes `task.task_type in {"feature", "fix", "refactor"}`, hard-codes `project.workflow_id == "development_secure"` by string literal, and embeds filename heuristics (`.md`, `docs/`, `tests/`, `test_*.py`).
   - `foreman/engine/evidence.py` hard-codes exactly two review kinds (`code`, `security`), git branch diffs, and `engine.test_run` events.

3. **Workflow definitions are project-wide, mutable in-place, and never pinned to tasks.**
   `workflow_id` lives only on `Project` (`foreman/domain/models.py`), not on `Task`. Even though `definitions` and `workspace_definitions` store `revision` numbers (`foreman/store/postgres_migrations.py`), shipped TOML files have no revision, tasks record no pinned workflow or role snapshot, and `foreman/engine/orchestrator/base.py` (`use_project_definitions`) calls `self.roles.clear(); self.roles.update(...)` in place—which is also a **thread-safety landmine** once `docs/adr/ADR-0051-several-tasks-at-once.md`’s parallel task threads land.

4. **Severe breadcrumb-fix accretion in the step loop and task unblock path.**
   - `foreman/engine/workflow_runner/base.py` is **1,175 lines**. Its core `_run_steps` loop directly wires in planner validation (`plan_fields`, `plan_problems`, `apply_plan`), frozen-file acceptance (`accept_frozen`), write-scope checking (`check_write_scope`), default-branch leak checks, merge-approval staleness (`_moved_since_approval`), and ask-loop caps (`_asks_in_a_row`).
   - `foreman/mutations/tasks.py` (`unblock_task`) has grown into a ~190-line branching maze handling six separate block recovery modes (`capped_step_block`, `unreadable_route_block`, `limit_block`, `timed_out_step_block`, `_write_scope_block`, `_past_cap`, `accepted_unchecked`), some inferred by **substring-matching `task.blocked_reason`** (lines 279, 365).
   - Meanwhile, the `tasks` table now has **45 columns** (`foreman/store/postgres_migrations.py`, plus migration 53), mixing work definition, git snapshots, workflow cursor, pause state, evidence blobs, and intake metadata. And `docs/adr/ADR-0041-workflows-route-on-facts-and-roles-declare-what-they-touch.md` alone accumulated ~720 lines of amendments patching edge cases in `write_scope` and `freeze`.

5. **Two silent correctness/security holes nobody asked about:**
   - **`verdict.py` verifies command *strings*, not command *exit codes*.** Foreman spent ~800 lines in `foreman/engine/verdict.py` and `foreman/engine/testing_commands.py` stripping shell wrappers and flags to prove a reviewer ran a test command. Yet `session_commands` (`foreman/engine/verdict.py`) only extracts `event.payload.get("command")` strings—never exit codes—and `tests_entry_problem` (`foreman/engine/verdict.py`) takes `"result": "passed"` straight from the reviewer agent’s JSON block. A reviewer can run `pytest`, watch it fail, claim `"result": "passed"`, and pass the guard.
   - **Any signed-in member can waive a merge guard.** While `authorize_gate_decision` (`foreman/mutations/gates.py`) enforces responsible-person/owner checks on `merge_approval`, `waive_merge` (`foreman/mutations/gates.py`) only calls `self._require_signed_in_person()`.
   - **`delete_task` erases audit history.** `foreman/mutations/tasks.py` deletes a task and all its events with no audit record, and retention prunes old runs/events—which already forced `docs/adr/ADR-0045-findings-and-the-escape-log.md` to invent a separate durable `task_merges` table.

### What to fix first before adding new workflow features

1. **Generalize run ownership** (introduce a `workflow_runs` or polymorphic scope owner so runs, worker steps, and events can belong to a task, sprint/batch, goal, finding, or project).
2. **Replace `unblock_task`’s 6-way event/string guessing** with an explicit persisted pause/block state and unify human recovery with the new transition/override model—retiring `merge_waivers` at the same time.
3. **Move methodology-specific checks (`_builtin:merge` before `mark_done`, `_builtin:run_tests` before `merge`, `planner`/`frozen` handling) out of universal validators and `_run_steps`** into explicit workflow-profile validators and step hooks/contracts.
4. **Fix `verdict.py` exit-code grounding and `waive_merge` authorization**, and fix in-place mutation of `self.roles`/`self.workflows` before enabling `parallel_tasks > 1`.

---

## 2. Principle 1 & The Sprint Level: Two Different Graphs, and the Wrong Upper Unit

*(Addresses Question 1 [Principle 1] and Question 6)*

### Why Principle 1 ("One kind of graph at two levels") is a false unification

A task’s workflow and a sprint’s task graph are **not** the same kind of graph:

- A **task workflow** is a **cyclic finite-state machine (XOR control flow)**: one active cursor (`workflow_current_step`), mutually exclusive transitions fired by outcomes (`approve`/`deny`/`updated`), loops, and retry budgets.
- A **sprint’s task graph** is a **concurrent dependency DAG (AND-join data/completion flow)**: multiple tasks run simultaneously (`parallel_tasks`), and a dependency edge means *all predecessors must reach `done`*.

Calling them "one kind of graph, joined by the same ordering that tasks already have through dependencies" breaks the moment you combine Principle 1 with Principle 5:
1. Tasks `T1`, `T2`, `T3` run in parallel and AND-join into sprint step `integration_check`.
2. `integration_check` fails and spawns fix task `T4`.
3. Now `integration_check` must **re-arm and run again** after `T4` finishes—while `T1..T3` do not re-run.

That is a **dynamic, cyclic fan-out/fan-in graph that mutates its own node set at runtime**. It is neither Foreman’s existing task FSM nor Foreman’s existing `depends_on_task_ids` DAG (which explicitly forbids cycles in `foreman/mutations/tasks.py` and forbids dependency edits after start at `foreman/mutations/tasks.py`). Mixing arbitrary sprint steps *between* tasks makes this dramatically worse: if an intermediate sprint step fails, does it take an FSM edge to another sprint step, block downstream tasks, or inject fix tasks into the middle of the DAG?

### Why "sprint" is also the wrong upper execution primitive

Foreman’s own `docs/adr/ADR-0046-what-a-project-consists-of.md` already states the truth:
> *"The past can be read three ways: by what it serves (capability and rule), by where it is (file and path group), and by intent (goal). **The sprint is only when.**"*

Look at `docs/sprints/current.md`: Foreman is on Sprint 76—a 4-task batch, not a Scrum timebox. And as `handoff/research-report.md` notes, Anthropic dropped sprint decomposition as models improved (Opus 4.6), keeping planning and end-of-round evaluation. Outside software Scrum, "sprint" makes even less sense: a Ray training campaign, a nightly regression suite, an `agts` search tree, or a cross-repo Goal (ADR-0046) is not a sprint.

### What to do instead

**Decouple the planning container (`Sprint` / `Goal`) from the execution primitive (`Workflow`).**

- Keep **Sprint** as an optional human planning/timebox queue (good for boards, tagging, and generated copies).
- Make the **upper execution unit** a **Workflow that can contain a `batch` / `tasks` step** (a step whose job is "run this set of child tasks—respecting their dependency DAG—to terminal state, then emit an outcome"):
  - A sprint’s workflow is then just an ordinary FSM: `run_tasks -> integrated_checks -> sprint_review -> release_gate -> release -> close_sprint`.
  - If `integrated_checks` fails and spawns fix tasks into the sprint, the FSM simply transitions **back to `run_tasks`** (which only runs unfinished tasks!), then back to `integrated_checks`—under a normal `max_visits` cap!
  - **No dynamic graph mutation, no mixing DAG edges with FSM edges, no second graph engine!**
  - The exact same outer workflow works for a 10-task sprint, a 1-task sprint (as frontier models grow stronger), a multi-repo Goal (ADR-0046), or a research campaign (where `controller` spawns candidate tasks and loops back to `run_tasks`!).
- **Cut:** arbitrary sprint steps interleaved "between certain tasks." If Task B depends on a heavy check or training run after Task A, either put that check as a step in Task A’s workflow, or put it in a separate task whose workflow runs that check and let Task B depend on it.

---

## 3. Evidence & Principle 3: Drop "Commit-Only" and "Engine-Only"

*(Addresses Question 4 and Question 1 [Principle 3])*

Principle 3 (*"Every recorded fact has a source (the engine, or an agent) and the commit it is about. A gate relies on engine-sourced facts..."*) gets the most important idea right—separating trusted evidence from agent self-reports—and gets two details wrong.

### Problem A: "And the commit it is about" breaks non-code and even multi-environment code

What is "the commit" for:
- a Ray training run whose result depends on `(code_commit, dataset_snapshot_hash, hyperparameters, seed, hardware)`?
- a live staging deployment check?
- a multi-repo system check (`docs/adr/ADR-0046-what-a-project-consists-of.md`) spanning three repositories?
- a design mockup or external API check?

Even for code, "tests passed on commit `abc123`" is incomplete without knowing *what ran* and *where* (Windows worker vs. Linux container, unit tier vs. full suite).

**Fix:** Replace `commit` with **`subject`**—an immutable structured reference (e.g., `{kind: "git_commit", repo, sha}`, `{kind: "artifact", digest, uri}`, `{kind: "entity_revision", entity, rev}`, or a bundle of them), plus execution context (`runner`/`worker`, command/check ID). Git commit SHA is just the most common `subject`.

### Problem B: "Engine-sourced facts only" at gates is unworkable—even inside Foreman today

Look at `foreman/engine/evidence.py` and `foreman/engine/builtins/completion.py`: Foreman’s own merge gate *already* requires `review_outcome == "approve"`, which is an **agent-sourced judgment**, not an engine-sourced fact. The engine can establish *process facts* (tests exited 0 on commit X; reviewer read files Y; diff didn't touch frozen files), not *semantic truth* ("does this satisfy acceptance criterion #3?").

Outside code, the gap is even wider:
- **Design / UI / UX** (like `docs/design/navigation-draft/README.md`): the engine can check valid HTML, zero console errors, and render 1440px/390px screenshots, but cannot judge layout quality or clarity.
- **Documentation & specs**: the engine can check link integrity, formatting, and schema rules, not accuracy or usefulness.
- **Exploratory research**: the engine can verify *provenance* (which files/URLs were actually fetched vs. fabricated), not synthesis quality.
- **Model training**: here the engine *can* gate mechanically—**only if** the engine owns the evaluation harness and holds out the validation/test data from the working agent (as confirmed by the METR RE-Bench and XGBoost findings in `handoff/research-report.md`).

### What to do instead: Four-level provenance + explicit gate requirements

Give every recorded fact/artifact a **`provenance`** level:
1. **`engine_executed`**: deterministic check run by Foreman or a trusted external executor (exit code, JUnit counts, holdout score, diff, artifact digest).
2. **`engine_observed`**: trace facts observed by the engine about an agent’s session (files read, commands run **with their actual exit codes**, commits produced, URLs fetched).
3. **`agent_attestation`**: an agent’s structured judgment/verdict/claim (review approval, criterion assessment, plan).
4. **`human_attestation`**: a named person’s approval or judgment bound to a specific `subject`.

Then **each gate declares the provenance it requires**:
- Mechanical invariants (tests pass, holdout > threshold, write-scope clean, frozen files untouched) require `engine_executed`.
- Qualitative gates (design, docs, code review semantics) require `human_attestation` OR `agent_attestation` from an independent role *grounded in* `engine_executed`/`engine_observed` facts—and the UI/audit record **visibly distinguishes mechanically verified gates from judgment-gated ones** instead of pretending every gate is engine-proved.

---

## 4. Task vs. Step (Principle 4): A Rule That Breaks on Real Work

*(Addresses Question 2 and Question 1 [Principle 4])*

Principle 4 (*"Changing the repository is a task; checking or acting on a result is a step"*) does not survive contact with reality—in fact, it breaks in **both** directions:

1. **Foreman’s own steps already change the repository:**
   - The `planner` step (`foreman/data/roles/planner.toml`) commits new test files to the branch.
   - `_builtin:merge` (`foreman/engine/builtins/merge.py`) renames `new-<slug>.md` ADRs, rewrites cross-references, and regenerates `docs/adr/README.md` inside the merge commit.
   - Sprint checkpoints (`foreman/engine/sprints.py`) write `docs/STATUS.md`, `CHANGELOG.md`, and sprint copies directly to git.
2. **Mechanical / deterministic repo writes should not be full tasks:**
   Version bumps, lockfile refreshes, codegen/protobuf/OpenAPI regeneration, release tags, or GitOps manifest updates (where *deploying* literally means committing an image digest to a repo) do not deserve a task key, developer session, code review, and merge gate.
3. **Training jobs and migrations straddle the line:**
   - A training run that runs on Ray and writes an experiment manifest, DVC pointer, or model card back to git both *acts externally* and *changes the repository*.
   - A database migration requires writing SQL (repo change), applying it to staging/prod (external action), and running smoke checks (check)—often coupled tightly.
4. **Legitimate tasks may never change the repository:**
   A research spike, a benchmark evaluation, an `agts` losing candidate (which your own reduction calls *"a task that ends without merging"*), or an operational investigation is a real unit of work with an owner, budget, workflow, and deliverable—with zero repo edits.

### Better principle to replace Principle 4

Replace *"changes repo = task"* with a rule based on **governance and isolation**:

- **A Task** is an independently scheduled, ownable unit of work with an objective, budget, and workflow (its output may be a merged branch, an unmerged candidate, a trained model, or a report).
- **A Step** is one execution stage inside a workflow (agent, command, external job, gate, or deterministic engine action).
- **The actual safety rule for repositories:** *No untrusted or judgment-based edit lands directly on a protected branch.* If an LLM needs to write prose (like updating a user manual after a sprint), it runs as a task (with a branch, review, and merge) because it is an **untrusted/judgment edit needing review and isolation**—not merely because it touches a file. Deterministic engine transforms (ADR numbering, generated copies, version tags) and branch-scoped steps (like `planner`) remain steps.

---

## 5. Overrides, Conditions, and Audit (Principle 2)

*(Addresses Question 5, Question 1 [Principle 2], and the owner’s branching question)*

### One append-only transition table: YES. Flattening overrides into `"fired_by"`: NO.

Unifying step outcomes, conditional routes, policy auto-approvals, and human gate decisions into a single transition record is a big win—it removes the split currently spread across `foreman/engine/workflow_runner/transitions.py`, `foreman/history/routes.py`, `foreman/mutations/gates.py`, and `merge_waivers`.

**However, for audit and compliance (SLSA Source Track v1.2, SOC 2 / ISO 27001 change management, regulated engineering), `"fired_by"` alone is insufficient.** Your own `handoff/research-report.md` got this right and Principle 2 accidentally smoothed it away. What compliance practice requires on top of the transition record:

1. **Explicit conformance class (`transition_kind`):**
   - `declared`: followed a normal workflow edge with all guards satisfied.
   - `rule_skip`: a declared conditional edge skipped optional step(s)—**must explicitly record which step(s) were skipped** and the **snapshot of facts/definitions evaluated** (today `foreman/history/routes.py` records `"changed:docs"` without recording the commit SHA, the matched file list, or the `path_groups` definition in effect—so editing `path_groups` later invalidates the audit trail!).
   - `policy_auto`: a declared gate auto-passed under policy—records the exact policy rule/layer.
   - `override` (break-glass): a person bypassed a failing guard or jumped off the declared path—**must explicitly record `bypassed_controls`** (which step/guard was skipped), `reason`, `actor` (never delegated to an agent), and `subject` version (commit/artifact hash).
2. **Authorization & separation of duties:**
   Overrides must require elevated project authority (e.g., `OWNER` / admin, not any signed-in member as `waive_merge` currently allows), and regulated projects should be able to flag or block self-overrides (same person filed/edited and overrode).
3. **Continuity & exception visibility (SLSA):**
   An override must trigger an automatic owner notification, appear in a dedicated exception ledger, and **taint/annotate downstream attestations** (a merge or release must visibly carry `"merged with override of: <control>"` so `"every merge passed review"` is never falsely claimed).
4. **Durability immune to retention and deletion:**
   Like `task_merges` (`docs/adr/ADR-0045-findings-and-the-escape-log.md`), transition and override records must not vanish when `prune_old_history` runs or someone calls `delete_task`.

### Answering the owner’s question on branching overrides + a surprise in the code

- **Owner’s question (`docs/directions/workflows-above-the-task.md`):** *"What if a point splits on two depending on outcome and goes to one next step or another different branch? Is this too crazy and cannot happen?"*
  Not crazy at all—and it works cleanly under the unified transition model. A step already branches on outcome and facts. A person overriding at a step simply picks the target step (either one of the declared branches or another step in the workflow) with a reason; if the chosen target skips any required step or failing guard along the declared path, the engine computes and records `bypassed_controls` on the override transition.
- **Note on Order of Work #5:** The handoff lists *"5. Conditions on transitions inside a workflow (on recorded facts only, such as changed paths)"* as future work—**but Foreman already implemented this!** `foreman/definitions/routes.py` and `foreman/history/routes.py` already support `when = ["label:...", "no_criteria", "changed:<group>", "changed_only:...", "visits:...", "planned", "frozen_touched"]`, used in `foreman/data/workflows/development_planned.toml`. Do not rebuild it; extend `TaskFacts` to read generic recorded step outputs instead of only git/task fields, and keep individual workflows small by putting `workflow_id` on each task (Order of Work #2) rather than cramming every task type into one mega-graph.

---

## 6. Fix Task vs. Reopening (Principle 5): Keep Immutability, Cut Automated Bisect

*(Addresses Question 3 and Question 1 [Principle 5])*

Split Principle 5 into its two halves—one is right, the other is a trap:

1. **Never reopen a finished (merged) task; create a linked fix task instead: RIGHT.**
   Reopening merged tasks corrupts cost attribution, merge history, review evidence, and escape accounting. In fact, `docs/adr/ADR-0045-findings-and-the-escape-log.md` and `foreman/engine/builtins/merge.py` already had to add defensive code for reopened-and-remerged tasks. **Action item:** restrict `reopen_task` (`foreman/mutations/tasks.py`) so it refuses tasks with a recorded merge (allowing reopen only for `cancelled` or unmerged hand-closed tasks).

2. **Locating the defect by automatically re-running the check across the sprint’s merge commits: WRONG as an engine mechanism.**
   Even though parallel merges land sequentially on `main`’s first-parent line (`docs/adr/ADR-0051-several-tasks-at-once.md` §4), automated bisect fails in four common real-world cases:
   - **Interaction bugs:** Task A changes a contract/schema; Task B builds against the old contract. Both pass alone; together on `main` they fail. Bisect mechanically blames whichever merged second, steering the fix agent toward the wrong task.
   - **Check/schema coupling:** Sprint-level integration checks often use tests, fixtures, or migrations introduced by *later* tasks in the sprint—re-running the sprint check on earlier merge commits either won't run at all or fails for irrelevant reasons.
   - **Flaky checks:** Bisecting a flaky E2E/Playwright or timing-sensitive test lands on a random merge commit and writes a false `introduced_by` record into your escape log.
   - **Resource & compute cost:** Re-running a 30-minute GUI suite on an exclusive resource or a multi-hour cluster job `O(log N)` times is unacceptable.

**What to do instead:** When a sprint/batch check fails, record the failure evidence (exact `main` SHA, check output, and the merge commits since the last green check) and spawn a fix task (or finding) **linked to the failing check and candidate commit range**, without forcing automated blame. Offer `git bisect --first-parent` as an **optional tool** a debugging agent (or an explicit fast-check workflow) can invoke when appropriate, and let root-cause attribution populate `introduced_by` after diagnosis (matching `docs/adr/ADR-0045-findings-and-the-escape-log.md` §5).

---

## 7. Research Loops (`agts`): Keep Search Out of the Engine, Fix the Missing Primitives

*(Addresses Question 7)*

*(Note: I did not read the `agts` repository on GitHub; this evaluation is based on the summary in `handoff/HANDOFF.md`.)*

**Verdict on architecture:** Agree with Claude’s top-level call—**do not build tree search into the core engine**, and **do not banish it to an opaque outside manager** (if `agts` runs as a black box outside Foreman, you lose the very auditability, cost tracking, and evidence trail Foreman exists to provide). Express it as a **workflow whose search policy lives in a pluggable controller step (or external API driver) operating over general Foreman primitives**.

However, **Claude’s three-part reduction of `agts` has one modeling bug and two missing primitives:**

1. **Modeling bug in (a): An evaluation budget is NOT a concurrency resource.**
   In `docs/adr/ADR-0051-several-tasks-at-once.md` §9 and `foreman/engine/step_resources.py`, a **resource** is a renewable semaphore/lease (`holders = N`, taken before a step and **given back** when the step ends). An evaluation budget ("at most 50 evaluations" or "$100 total spend") is a **consumable quota**—it is never given back. Modeling a consumable budget as a leased resource will corrupt the resource abstraction; model it under **budgets/limits** (alongside `cost_limit_per_sprint_usd` and `max_filings_per_task`).

2. **Missing primitive #1: Task `base_ref` / parent-commit lineage.**
   Today every task branches from `project.default_branch` (`foreman/engine/orchestrator/tasks.py`) and diffs against `default_branch`. A tree search (`agts`) expands a *winning candidate commit*, not `main`. Without optional `base_ref` on a task (and retaining non-merged candidate refs until the campaign ends), your three parts can only express **flat parallel sampling (Best-of-N)**, not tree search.

3. **Missing primitive #2: Typed step output artifacts + true isolation for hidden evaluation.**
   - The controller step needs structured, queryable scores/metrics from each candidate’s evaluation step (not scraping free-text `outcome_detail`).
   - True hidden evaluation requires that the worker executing the candidate **cannot read** the holdout data or scoring script. Because the `developer` step currently runs **unsandboxed** (`docs/ARCHITECTURE.md`), hidden evaluation only holds if the evaluation step is dispatched to a **separate isolated worker/executor** holding the secret/holdout dataset (which fits `docs/adr/ADR-0047-central-server-and-workers.md`’s worker labels + step-scoped secrets).

All four of those primitives—non-merging workflows, optional `base_ref`, typed step artifacts, and consumable budgets—are genuinely general and pay off across coding, ML training, and research alike.

---

## 8. What Else You Are Not Seeing (and a Revised Build Order)

*(Addresses Question 9 and "What is missing / What to cut" from Question 1)*

### 1. The irony between the research report and Foreman’s own prompts & workflow
Your own `handoff/research-report.md` concludes that heavy in-step prescription hurts frontier models and wastes tokens. Yet Foreman’s shipped role prompts are massive legal contracts:
- `foreman/data/roles/code_reviewer.toml`: **311 lines**
- `foreman/data/roles/planner.toml`: **205 lines**
- `foreman/data/roles/developer.toml`: **194 lines**

Worse, look at `foreman/data/workflows/development.toml`: step `test` runs `_builtin:run_tests` on the branch head, and immediately afterward step `review` (`code_reviewer.toml` lines 121–148) **forces the frontier-model reviewer to build and re-run tests itself** (and `verdict.py` refuses approval if it doesn't!). When the engine *already* ran the suite deterministically on the exact same commit one step earlier, making the reviewer re-run tests burns tokens, time, and sandbox setup for zero additional engine-sourced evidence—unless the reviewer is running *different*, targeted checks (like UI screenshots or adversarial probes). That is a textbook breadcrumb rule left over from earlier workflow iterations.

### 2. Async / long-running external steps vs. blocking engine threads
`docs/adr/ADR-0051-several-tasks-at-once.md` runs parallel tasks in blocking Python threads holding DB connections, and `_builtin:run_tests` (`foreman/engine/builtins/run_tests.py`) runs a synchronous subprocess or blocks polling a worker. If Order of Work #3 ("a general command step") is built as a synchronous subprocess wrapper, it will immediately break on **multi-hour Ray/Slurm training jobs and CI/CD pipelines**, where a server restart must not lose or re-submit a running external job. Design the general execution step contract around **`submit` (persists external handle) -> `poll/observe` (idempotent across restarts) -> `cancel`**, even if the first local shell implementation runs synchronously behind that interface.

### 3. Enforce a deletion budget—otherwise the five principles become Layer #4
Every time a new general mechanism lands, explicitly delete the special case it replaces:
- Unified transition + override record lands → **delete `merge_waivers`** and collapse `unblock_task`’s six special-case branches.
- General command step lands → **express `_builtin:run_tests` as a configured command step**, not a separate executor.
- Typed step artifacts + generic provenance land → **retire hard-coded `EvidenceBuilder` (`code`/`security`-only) and `WorkflowRunnerBase`’s planner special cases**.

### 4. Revised order of work

The proposed 6-step order has two sequencing issues: it builds new layers before fixing the schema/validator blockers, and it lists transition conditions (#5) that already exist in `foreman/history/routes.py` while deferring the highest-ROI telemetry (#6) to last. A tighter sequence:

1. **Foundation & consolidation (missing from your list):**
   - Lift `task_id NOT NULL` on `runs` / `events` / `worker_steps` (introduce `workflow_run` / polymorphic scope).
   - Pin `(workflow_id, definition_snapshot/revision)` on `Task` (and fix `use_project_definitions` in-place dict mutation).
   - Move git/merge/test laws out of `_soundness_errors` into a methodology validator so non-merging and command-step workflows are valid.
   - Fix `verdict.py` exit-code verification and `waive_merge` authorization.
2. **Typed facts/artifacts with 4-level provenance + `subject` (not commit-only)**, and the **general command/job step** (`submit`/`poll`/`cancel` seam, typed output artifacts; `_builtin:run_tests` migrated onto it).
3. **Unified transition & override ledger** (with `transition_kind`, `bypassed_controls`, owner authorization, durable non-prunable storage, and retiring `merge_waivers` + `unblock_task` sprawl), plus **per-task workflow selection** (`workflow_id` on `Task`).
4. **First-pass / disagreement / gate-reversal telemetry** (moved up from #6—cheap once steps 2–3 exist, and immediately tells you whether your prompts, models, and gates are actually paying for themselves, including whether trimming the 311-line reviewer prompt helps).
5. **Outer workflows above tasks** (a workflow with a `run_tasks` batch step + post-batch steps + fix-task creation under a cap, usable for sprints, goals, and campaigns—*without* automated merge-bisect).
6. **Drawn graph UI & remaining research-loop primitives** (optional `base_ref`, consumable budgets, isolated evaluation workers).

---

## What I Did Not Read or Could Not Check

- **Did not read `agts` on GitHub** (this session had no shell/network access and stayed inside this directory); all remarks on `agts` rely on the summary in `handoff/HANDOFF.md`.
- **Did not read the primary 2025–2026 papers** cited in `handoff/research-report.md` (including arXiv 2612.02442 Freehand and other 2026 preprints). My critiques of audit/compliance and workflow orchestration rely on general knowledge of SLSA Source Track v1.2, SOC 2 / regulated change-management practice, and workflow engines (Temporal, Buildkite, GitHub Actions, Dagster)—high confidence on those engineering/compliance patterns, no independent verification of the 2026 benchmark numbers.
- **Did not read `foreman/runner/`** (`claude_code.py`, `codex.py`, `worker_steps.py`, `command.py`, `process.py`), so I could not check whether `agent.command` events currently store tool exit codes in Postgres—only that `foreman/engine/verdict.py` does not read or verify them.
- **Did not read `docs/adr/ADR-0018-*.md`, `ADR-0025-*.md`, `ADR-0040-*.md`, `ADR-0050-*.md`, `ADR-0052-*.md`** directly (relying on their summaries in `docs/ARCHITECTURE.md` and code docstrings), nor did I read `foreman/store/` beyond `foreman/store/postgres_migrations.py`, `foreman/api/`, `foreman/services/`, `frontend/`, `tests/`, `git log`, or the unmerged `parallel_tasks` branch.
