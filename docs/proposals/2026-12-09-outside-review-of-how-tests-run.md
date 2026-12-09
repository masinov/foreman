# An outside review of how tests run

- Date: 2026-12-09
- By: Gemini 4 Neon (high), run through the `agy` command line on a read-only copy of this repository at `main`, asked by Claude for the owner ("Ask agy gemini 4 neon for a second opinion").
- What it was given: what was observed (three runs of one suite on one commit), Foreman's record for five days, the owner's position in his words, the research (`docs/proposals/2026-12-09-testing-practice-for-coding-agents.md`), six questions to answer with a method of its own first, and then Claude's proposal to criticise.
- What became of it: `docs/adr/ADR-0054-a-test-result-is-established-once.md`. Claude checked its claims about the code by reading; they held. Three of its points changed the design: no "check" concept beside the command step; both prompts change together; and, for a project whose tests need a person's desk, the whole slow suite once per sprint. One point was not taken: turning off the rule that an approval lists a test run, because the arrangement before ADR-0052 shows what a reviewer does without it.
- "Project P" is this repository and "Project D" another project. `handoff/HANDOFF.md` was the request and is not kept; `handoff/research_report.md` is the research named above.
- Its text is below as it wrote it, with links turned into paths.

First, one factual correction to `handoff/HANDOFF.md` (L90-L91): `tests.result` **already** stores test counts (`tests`, `passed`, `failed`, `skipped`, `files`) and up to 50 `failed_tests` in `counts` (`foreman/engine/step_facts.py` (L200-L222), `foreman/domain/facts.py` (L217-L234), `foreman/engine/builtins/test_report.py` (L26-L57)) whenever the command writes JUnit XML to `FOREMAN_TEST_REPORT_DIR` (`foreman/engine/builtins/run_tests.py` (L94)). If `counts` is null today, the gap is the projects' test commands not writing JUnit XML—plus the fact that Foreman does not record *passing* test names or deselected counts.

---

## 1. My Method (Questions 1–5)

**One rule:** Separate **working feedback** (fast, targeted, uncredited), **engine verification** (each required command run once per commit by Foreman and recorded as an `engine_ran` fact), and **review** (judgement plus targeted probes, never regression re-runs). Match how often a suite runs to the cost of the resource it consumes.

### Who runs what, when, and how many times (Q1)
1. **Developer (during work):** Runs fast, targeted tests only—files it added or changed, tests for modules it touched, and fast static checks. These runs are for fast feedback, never merge evidence.
2. **Engine (authoritative verification):** Runs each required verification command **once** on the task's commit as a `_builtin:command` step (ADR-0053 (`docs/adr/ADR-0053-workflows-on-record.md`, L194-L200), absorbing `_builtin:run_tests` with JUnit/TRX report parsing). Before running, the step checks the ledger: if a passing `engine_ran` fact already exists for that `(command, commit)` on a clean tree with `tests > 0`, reuse it; never reuse a failure.
   - **Task workflow:** Runs fast/cheap commands, routed by `changed:` / `changed_only:` path groups (ADR-0041 (`docs/adr/ADR-0041-workflows-route-on-facts-and-roles-declare-what-they-touch.md`, L61-L62)).
   - **Sprint workflow:** Runs slow or scarce-resource suites once on the integrated branch, creating a linked fix task on failure (ADR-0053 (`docs/adr/ADR-0053-workflows-on-record.md`, L99-L111), L204-L213 (`docs/adr/ADR-0053-workflows-on-record.md`, L204-L213)).
3. **Reviewer (after engine verification):** Runs **zero** regression suites. Reads the engine's `engine_ran` fact for the branch head, checks acceptance criteria and test quality, and runs commands only for unproven criteria or a specific doubt.
4. **On merge sync (`completion:updated`):** If `main` moved (`foreman/engine/builtins/merge.py` (L512-L516)), re-run the task-level engine test step on the new commit, but do **not** loop a clean non-conflicting sync back through full code review (which `foreman/data/workflows/development.toml` (L82-L85) + L36-L39 (`foreman/data/workflows/development.toml`, L36-L39) does today).

### Project P vs. Project D (Q2)
- **Project P (10 min on server): Yes, one full run per code task.** Ten minutes on a headless server hits the CI ten-minute rule and catches the ~1-in-9 post-handover failures immediately. Cut the waste by removing the developer's full run, removing the reviewer's re-run, and routing `changed_only:docs` (14 of 60 merges, `handoff/HANDOFF.md` (L89)) to doc/memory checks only. Do not put `pytest-testmon` in the gate yet: its documented leaks (`handoff/research_report.md` (L138)) are a bad trade for ~20% end-to-end savings (L35 (`handoff/research_report.md`, L35)).
- **Project D (15 min on owner's Windows PC): No, do not run the full screen suite per task.** In 64 runs, 6 of 8 failures were flakes or desk interference and at most 1 may have been a cross-area regression (`handoff/HANDOFF.md` (L80-L84)). Instead:
  - **Per task (engine):** Build + all 575 host-free unit tests (with `TreatNoTestsAsError`, `handoff/research_report.md` (L142)) + only the screen-test files added or edited by the task.
  - **Per sprint / idle desk window:** The full 61-test screen suite runs once on the integrated branch when the desk is free, with a precheck that returns `not_run`/deferred (never `failed`) if the desktop is occupied, locked, or on the wrong display scaling.
  - **Outside Foreman:** Fix the 3 flaky unit tests and share a host CAD session across compatible screen tests.

### Developer agent tests (Q3)
Yes, but **targeted only**: new/edited test files, tests for modified modules, and fast build/lint checks. Remove the instruction to "run the test suite yourself" (`foreman/data/roles/developer.toml` (L102-L103)—which is also stale, saying tests run "after review"). Give the prompt single-test/fast commands alongside `ask` (L119-L126 (`foreman/data/roles/developer.toml`, L119-L126)).

### Reviewer agent tests (Q4)
**None of the regression suite.** Turn off `approve_needs_tests = true` (`foreman/data/roles/code_reviewer.toml` (L222), enforced in `foreman/engine/verdict.py` (L693-L722)) and remove "run them yourself" (`foreman/data/roles/code_reviewer.toml` (L121-L152)). In 122 reviews, re-running tests caught zero issues (`handoff/HANDOFF.md` (L71-L77)). Let the reviewer run commands **only** for unproven acceptance criteria (e.g. screenshots, CLI probes, or one specific edge case it doubts).

### Bounding monotonic test growth (Q5)
Keep it lightweight across three places—no new subsystem:
1. **Reviewer checklist:** Flag redundant tests, mock-heavy change detectors, and screen tests that should be unit tests (S3, or S2 if egregious). Surface edits to *pre-existing* test files explicitly in the review context so test weakening is visible while legitimate cleanup stays allowed.
2. **Developer prompt:** Write tests only for new/changed behavior at the lowest layer that proves it; update or delete obsolete tests instead of stacking new ones beside them.
3. **Sprint-level visibility:** Read `tests.result.counts` and `duration_seconds` (`foreman/engine/step_facts.py` (L208-L209)) to surface test-count growth, duration-budget warnings, and repeated flaky test names as findings for a person to demote or quarantine—never auto-delete by coverage (`handoff/research_report.md` (L124)).

---

## 2. Where I Agree and Disagree with the Owner (Question 6)

- **Where he is right:** Triple-running one suite destroys the point of a workflow engine; agents do over-add tests and rarely prune; and avoiding "bread crumb" features in favor of clean abstractions is essential.
- **Where he is wrong:**
  1. The Linux kernel rename analogy (`handoff/HANDOFF.md` (L103-L106)) breaks on Python (dynamic references) and on Project D (every source project feeds the host plugin, so dependency selection selects everything: L85-L86 (`handoff/HANDOFF.md`, L85-L86)). The kernel skips pre-merge suites only by paying with 6–10 weeks of stabilization and reverts (`handoff/research_report.md` (L22-L24)).
  2. The developer's own run cannot replace the engine's: 17 of 145 (~12%) test-step runs failed after developer handover (`handoff/HANDOFF.md` (L74)). Cut the developer's full run and the reviewer's run, **not** the engine's.
- **What he is not seeing:**
  1. **Foreman itself mandated the triple run**, not just LLM habit: `foreman/data/roles/developer.toml` (L102), `foreman/data/roles/code_reviewer.toml` (L125-L128), and hard-coded `approve_needs_tests = true` (L222 (`foreman/data/roles/code_reviewer.toml`, L222), `foreman/engine/verdict.py` (L693-L722)).
  2. **Flakes silently corrupt `model_ladder`:** Under ADR-0041 (`docs/adr/ADR-0041-workflows-route-on-facts-and-roles-declare-what-they-touch.md`, L221-L222), every test-step failure—including desk interference or a timing flake—counts as a failure of `develop`, bouncing the task back to edit working code and burning escalation slots.
  3. **Project D's real bottleneck is suite hygiene and desk contention**, not test selection.

---

## 3. Critique of Claude's Proposal (Section 6)

- **Is `"check"` needed or one concept too many?** **One concept too many.** Foreman already has `_builtin:command` (ADR-0053 (`docs/adr/ADR-0053-workflows-on-record.md`, L194-L200)), `path_groups` (`foreman/domain/settings.py` (L236)), `needs`/resources (`foreman/definitions/needs.py` (L48-L105)), and merge fact requirements (ADR-0053 (`docs/adr/ADR-0053-workflows-on-record.md`, L170-L174)). Claude's own earlier direction concluded that a test tier is just a workflow step, not a new subsystem (`docs/directions/tests-designed-not-only-watched.md` (L93-L103)). Putting check definitions, paths, and machine needs in a repo file splits configuration between repo and DB and lets a developer agent edit the rules gating its own branch (violating `docs/directions/tests-designed-not-only-watched.md` (L91)).
- **Simpler method:** Keep `_builtin:command` (with optional JUnit/TRX parsing and worker support—extending `_BUILTINS_ON_A_WORKER`, `foreman/definitions/needs.py` (L43)) and add commit-scoped pass reuse directly to it. No `"check"` entity.
- **What is wrong with Claude's proposal:**
  1. **Rule 4 contradicts his own reservation:** Centering the design on per-check path lists (`handoff/HANDOFF.md` (L156-L158)) when they excuse 0 of 40 tasks in Project D (L165-L166 (`handoff/HANDOFF.md`, L165-L166)) over-builds for a problem `changed_only:docs` already solves.
  2. **Changing the developer prompt last (L176-L177 (`handoff/HANDOFF.md`, L176-L177)) is backwards.** Leaving the developer running the full suite keeps 15 minutes of desk-blocking waste on Project D, and you cannot measure the effect of dropping it until you drop it. Change both `code_reviewer.toml` and `developer.toml` together and watch the ledger's failure rate.
  3. **Missed code blockers in Foreman:** `foreman/definitions/workflows.py` (L733-L750) hard-codes `_builtin:run_tests` on every path to `_builtin:merge` (blocking both `changed_only:docs` skipping tests and `_builtin:command`), even though `foreman/engine/builtins/completion.py` (L277-L278) already skips proof checks for non-implementation tasks. Also unaddressed: `verdict.py:693-722` and `merge.py:512-516` (`completion:updated` -> `test` -> `review`).
- **What is missing:** Flake/desk-state handling (retry-failed-only, `not_run` on occupied desk), zero-test pass rejection, and anything addressing test-suite bloat (Q5).
- **Option A vs. Option B for Project D:** **Choose B, plus fix host startup.** Option A locks the owner's PC for 15 minutes on every task to catch a ~1.5% cross-area regression rate (at most 1 of 64 runs) while generating ~10% flake/desk false alarms. Project D is a single-owner repo where a brief broken `main` caught at sprint end (or an idle window) is far cheaper than 15+ hours of desk lockouts. Option B also directly measures the real escape rate—and if sharing one CAD instance cuts the full run from 15 minutes to ~2 minutes, A becomes cheap enough to revisit.

---

## 4. Where I Doubt the Research Report

`handoff/research_report.md` is disciplined about source quality, but four recommendations overreach:
1. **"New test must fail with the change reverted" (L162 (`handoff/research_report.md`, L162), L166 (`handoff/research_report.md`, L166)):** Works for bug fixes, breaks on new-feature tasks (reverting new APIs causes compile/import errors, proving nothing about assertions) and doubles slow build cost.
2. **Bisect by task on sprint failure (L164 (`handoff/research_report.md`, L164), L179 (`handoff/research_report.md`, L179)):** Contradicts ADR-0053 (`docs/adr/ADR-0053-workflows-on-record.md`, L209-L213) and fails badly on a flaky 15-minute desktop suite (matching Google's 77% culprit accuracy at L50 (`handoff/research_report.md`, L50)).
3. **Failing the gate on a suite time budget (L166 (`handoff/research_report.md`, L166)):** Punishes whichever unrelated task happens to tip runtime over the threshold; emit a sprint finding instead.
4. Several headline agent figures (coverage gain, 80.2% weak oracles, post-solution steps) come from abstract-only or unreviewed 2026 preprints on single-issue benchmarks—use them as intuition, not hard thresholds.

---

## 5. What I Am Unsure Of (and What Evidence Would Settle It)

1. **Project P's 9 post-handover test failures (`handoff/HANDOFF.md` (L74)):** Were they real cross-module regressions, lint/import-rule failures, flakes, or developers forgetting to re-run after a last edit? *Evidence:* Classify those 9 runs from the ledger (`tests.result` + `step.changes`).
2. **Developer retry cost after dropping the full run:** How much does the post-handover failure rate rise when developers run targeted tests only? *Evidence:* Change `developer.toml` and `code_reviewer.toml`, then compare failure rate and total wall-clock/tokens over the next 30 tasks per project.
3. **Project D's true cross-area screen regression rate:** Only 1 of 64 runs *may* have been one, unchecked against the diff (`handoff/HANDOFF.md` (L80-L84)). *Evidence:* Check that one diff now, then track sprint-end screen-suite failures under Option B for 2–3 sprints.
4. **Whether Project D's CAD host can safely share one instance across screen tests:** *Evidence:* A timed spike running 5–10 screen tests in one host session (checking state leakage and speedup).
