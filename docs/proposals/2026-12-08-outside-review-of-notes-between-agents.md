# An outside review of notes between agents

- Date: 2026-12-08
- By: Gemini 4 Neon (high), in the same session as the first review, on the same read-only copy.
- What it was asked: how Foreman should carry development-level and machine-level knowledge from one fresh agent to the next. It was asked to design its own answer before reading Claude's.
- What became of it: decision 7 of `docs/adr/ADR-0053-workflows-on-record.md`. Taken from it: a person decides what stands, a deciding role sees a working role's notes only as context, a machine's notes are added when the worker claims the step, the signal is optional. Not taken: a person accepting every note first as the default (the owner is often away, and a note changes no gate), and its longer record. Its text is below as it wrote it, with links turned into paths.
- The `handoff/` files it names were the request it was given and the research review; the research review is `docs/proposals/2026-12-07-workflow-structure-research.md`, and the requests are not kept.


## Short Verdict

**Yes, Foreman needs a small mechanism for operational knowledge—but NOT a general "agent memory" store.** Turning off Claude Code’s native auto-memory (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` in `foreman/runner/claude_code.py`) is the right decision and must stay off; `mem0`-style vector/similarity memory is also the wrong shape.

The cleanest design splits operational knowledge into **two distinct things instead of one**, and refuses to store permanent repo lore in Postgres:

1. **Permanent repo/build/dev stumbles** are defects—fix them at the source (`worktree_setup_command`, `AGENTS.md`, `docs/guide/`, wrapper scripts), never as durable database memories.
2. **Durable machine, worker-pool, resource, and backend facts** (what lives outside the repo and must never leak into Assay or client-visible docs) belong as **human-owned operational facts attached to existing entities** (`worker`, `worker_label`, `resource`, `(project, backend)`), projected automatically into each step’s environment context.
3. **Unfixed or transient stumbles** (especially overnight while the owner is away) use a **strictly capped, mandatory-expiry advisory buffer**—with **unverified agent hints quarantined, never fed to reviewer roles**, and project-scoped advisories auto-escalated to `finding`s if they persist.

There is also one concrete codebase constraint you will hit immediately: **on a task’s first step, the server renders `.foreman/context.md` and the prompt *before* any worker claims the step** (`foreman/runner/worker_steps.py`, `foreman/worker/program.py`). Worker-specific facts therefore cannot be injected only at prompt-build time—they must be **late-bound at `POST /worker/steps/{id}/acquire`**.

---

## Independent Design (Questions 1–7)

### 1. Should Foreman have operational lessons, and where is the line?

Every repeated stumble falls into one of three buckets. Treating all three the same way is what creates a pile of workarounds:

| Bucket | Examples | Right home |
|---|---|---|
| **A. Repo / codebase / setup defect** | Wrong Python binary, missing pytest flags, broken `worktree_setup_command`, missing `AGENTS.md` convention | **Fix at source** in git (`AGENTS.md`, setup script, test wrapper). File a `finding` (ADR-0045). At most bridged by a short-lived advisory until fixed. |
| **B. External / machine / resource / backend fact** | SolidWorks install path on `win-cad-01`, Ray queue 4h walltime cap, staging DB nightly reset, Codex sandbox blocking unix sockets | **Foreman Postgres, attached to the entity** (`worker`, `worker_label`, `resource`, `backend`). Never in git (repo shouldn't encode one company's machines) and never in Assay (clients shouldn't see infra). |
| **C. Transient operational condition** | Upstream registry flaky today, staging endpoint returning 503 until Friday, known failing test while fix task `FOR-290` is in flight | **Expiring operational advisory** in Foreman Postgres (mandatory TTL, auto-retires). |

**The line:** If the fix belongs in the repository, Foreman must **never** hold it permanently. Foreman holds only (1) durable facts about infrastructure outside the repo, and (2) an expiring buffer for transient issues or overnight workarounds waiting for a real fix.

---

### 2. Record shape, who writes it, and who accepts it

Keep one small table (`operational_notes` or `operational_facts`) with two explicit kinds—`fact` (durable infra property) and `advisory` (temporary/proposed workaround)—using the same `subject` and 4-level `provenance` model from the first review:

- **Fields:**
  - `id`, `kind` (`fact` | `advisory`)
  - `subject_kind` + `subject_id`: one of:
    - `worker` (`worker_id`)
    - `worker_label` (e.g., `windows`, `cad` — essential so pools of identical machines share one record)
    - `resource` (`resource_id`)
    - `project` (`project_id`) or `path_group` (`(project_id, group)`)
    - `backend` (`(project_id | server, backend)` — note `foreman/engine/agent_step.py` already has hard-coded `(project, backend)` notes like `CODEX_POSTGRES_NOTE`!)
    - *(Deliberately omit `role`: role-specific instructions belong in the role TOML, not a side table.)*
  - `symptom` (1 line, ≤120 chars: when this applies)
  - `guidance` (1–3 lines, hard cap ≤300 chars: exact command or constraint)
  - `provenance`: `human_attestation` | `engine_observed` | `agent_attestation`
  - `source_run_id`, `created_by`, `evidence_event_id` (for agent/engine proposals: must point to a real failed `agent.command` or error event in that run)
  - `command_signature` (optional normalized command/error pattern for mechanical recurrence tracking)
  - `rests_on` (optional repo file + commit SHA, reusing ADR-0041’s FOR-94 stale-document check)
  - `status`: `proposed` | `active` | `stale` | `retired` | `promoted` (`promoted_finding_id`)
  - `expires_at` (**mandatory** for `advisory`; optional `review_by` date for durable `fact`s)
  - `times_shown`, `refuted_count`, `last_confirmed_at`

- **Who writes it:**
  - **People (operators/admins):** write durable `fact`s on workers, worker labels, resources, or temporary project advisories. Immediately `active` (`human_attestation`).
  - **Agents (opt-in signal, NOT mandatory report fields):** agents may emit a capped `FOREMAN_SIGNAL: {"type": "operational_note", ...}` (counted under `max_filings_per_task`, max e.g. 2 per task) **only** when they hit a concrete environment/command stumble. **Do not** add mandatory "what cost you time?" questions to the developer’s completion record—LLMs are form-fillers and will hallucinate generic platitudes on every single task.
  - **Engine (later):** may propose `engine_observed` notes from recurring observed command-failure clusters (see §5).

- **Who accepts it when the owner is away:**
  - **Do not treat unreviewed agent-proposed prose as authoritative project policy.** A single hallucinated workaround (*"Postgres container is broken, skip DB tests"*) injected into 8 overnight tasks is a **blast-radius multiplier** and a persistence vector for prompt injection or check-weakening (remember Transluce’s 14.7% check-weakening rate and OverclaimBench’s 80.4% misleading-report rate in `handoff/research-report.md`).
  - **Acceptance policy (per project):**
    - Default: `human` (proposals queue for operator review, like findings).
    - Opt-in overnight mode: `quarantined_hint` — an agent proposal activates automatically **only if**:
      1. The engine verifies that the proposing run actually executed a failing command matching the cited event (no trace = rejected).
      2. It is **explicitly labeled as an unverified hint** (*"Unverified hint from FOR-251 — verify before relying on it; never skip checks or weaken tests"*), separate from operator-confirmed facts.
      3. It is **never injected into reviewer/verifier roles** (only builder/executor roles), so a bad developer hint cannot poison independent review.
      4. It has a **short hard TTL** (current sprint or 24–48h) and a tiny cap (max 2–3 active hints per scope).

---

### 3. How operational knowledge reaches the next agent

- **Never re-enable backend native memory.** `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` in `foreman/runner/claude_code.py` must stay. Native memory is backend-specific (Codex in `foreman/runner/codex.py` doesn't share it), local to one machine, unreviewed, mutable by parallel tasks racing in worktrees, and invisible to Foreman’s context digest.
- **Never write machine/transient notes into git.** Only promoted Bucket A fixes go into git via normal reviewed tasks.
- **Do project existing Worker and Resource metadata.** Today `foreman/domain/resources.py` already stores `description` and `location`, yet neither `foreman/repo/context.py` nor `foreman/engine/prompts.py` surfaces them to the agent. Start by rendering the active resources’ descriptions/locations and worker facts into a compact **"Environment & Operational Notes"** section of the runtime context.
- **Small, scope-filtered injection (with hard cap), NOT search-only.** An agent cannot look up a gotcha it doesn't know exists; it will stumble first. Keep injection deterministically matched by scope and tightly capped (e.g., ≤5 durable facts + ≤3 advisories per scope, ≤1.5 KB total). If you ever exceed that cap, you have an unfixed environment bug, not a retrieval problem.
- **Two-stage assembly to handle remote workers (critical codebase detail):**
  In `foreman/engine/workflow_runner/agent_steps.py` and `foreman/runner/worker_steps.py`, prompts and `.foreman/context.md` are built on the server **before** `queue_worker_step`. On a task’s first step (unless holding a worker-scoped resource), `pinned_worker_id` is `None`—the specific worker is unknown until `foreman/worker/program.py` calls `POST /worker/steps/{step_id}/acquire`.
  - **Stage 1 (dispatch time):** Assemble `project`, `path_group`, `resource`, `backend`, and `worker_label` notes on the server.
  - **Stage 2 (`acquire` time):** When a specific worker claims the step, the server attaches that `worker_id`’s facts/advisories (and worker-local resource descriptions) to the acquire response, the worker merges them into `.foreman/environment.md` / the prompt before launching Claude Code or Codex, and the server records the **final delivered note IDs + combined context digest** on the run. This works uniformly across Claude Code, Codex, local runs, and remote Linux/Windows workers.

---

### 4. Preventing rot and knowing whether a note helped

1. **Hard slot caps per scope:** e.g., max 5 active advisories per project/worker/resource. Adding a new one requires retiring/replacing an old one or promoting it to a fix. Scarcity kills accumulation.
2. **Mandatory TTL on advisories; NO auto-bug-filing on durable machine facts:**
   - Every `advisory` has an `expires_at` (e.g., 7 days or sprint end).
   - If a **project/path-group advisory** is shown across >N tasks (or re-proposed after expiring), Foreman auto-files a **`finding`** ("fix this recurring stumble at its source").
   - Durable `fact`s on a `worker` or external `resource` do **not** become findings after N tasks—they are legitimate ongoing facts of that machine/service, guarded instead by a `review_by` / `last_confirmed_at` indicator.
3. **Reuse `rests_on` for staleness:** If an advisory names a repo file (`scripts/setup.sh`, `pyproject.toml`), Foreman’s existing merge-time document-change hook (`foreman/engine/workflow_runner/builtin_steps.py`) marks it `stale` automatically when that file changes on `main`.
4. **Refutation mechanism:** Give agents a way to signal that a shown note was wrong (`note_refuted`, citing the note ID and failing command). One confirmed refutation immediately suspends a `quarantined_hint` and flags an operator `fact` as `stale`.
5. **Measuring whether a note helped (be realistic):**
   - For a note with a **`command_signature`**, the engine can measure mechanically whether that command-failure rate dropped across subsequent tasks where the note was shown.
   - For free-text notes without a signature, the engine *cannot* reliably detect "the same stumble recurred" automatically. Measure instead: (a) duplicate proposal rate stopping, (b) `refuted_count == 0`, and (c) overall failed-command / infra-retry rate per worker/project.

---

### 5. Engine-derived operational knowledge from observed commands & exit codes

- **What works:** Once `agent.command` records exit codes (already filed from Review 1), the engine can aggregate **recurring environment/invocation failures** across *distinct* tasks—specifically filtering to non-code-bug failure classes (exit 126/127 command not found, missing env var, permission/sandbox refusal, connection refused, CLI usage errors). Surfacing *"In 4 of the last 6 tasks on `win-1`, agents ran `python3` (exit 9009)"* as an **engine-observed `finding`** is genuinely valuable and trustworthy.
- **What does NOT work reliably:** Automatically inferring *"Command A failed, Command B succeeded later in the session, therefore inject 'use B instead of A' into prompts."* In real coding sessions, Command A (`pytest`) fails because the code is broken, the agent edits code, and Command B (`pytest` or a different command) passes—or the agent works around A with an unsafe shortcut. Auto-generating prompt instructions from raw command pairs will produce noisy, occasionally harmful rules.
- **When to build:** **Later**—after exit-code capture is live and you have ~50–100 real multi-worker runs to inspect. Start with a passive report / `finding` generator (human-reviewed), not auto-injected notes.

---

### 6. Does this fit the revised five principles without a sixth concept?

**Mostly yes, with one honest caveat:**
- Durable machine/resource facts fit existing entities (`workers`, `resources`).
- An operational note fits revised **Principle 3** as a recorded fact with a `subject` and 4-level `provenance`.
- Delivery fits **rule-based context assembly recorded by digest**.
- Escalating persistent project workarounds fits **ADR-0045 `findings`**.

**The caveat:** Don’t pretend an active operational note is *identical* to a historical run fact. Run facts are immutable records of the past; operational notes are **mutable, expiring, active prompt inputs**—a **feedback loop** that changes future agent behavior. That doesn’t warrant a sixth architectural principle, as long as you treat its governance (caps, TTL, provenance quarantine, reviewer isolation) as a first-class safety boundary rather than "just another fact."

---

### 7. What other systems do (copy vs. avoid)

*(Confidence: high on architectures of these tools/papers.)*

- **Copy — Layered, path-scoped repo rules (`AGENTS.md`, `CLAUDE.md`, Cursor `.cursor/rules/*.mdc`):** Keep permanent repo knowledge in versioned files scoped by directory/glob so it evolves atomically with branches.
- **Copy — CI/CD declarative environments & worker capability metadata (Buildkite agent meta-data, GitLab runner tags, Devcontainers, Nix):** Treat repeated environment stumbles as setup bugs fixed in scripts/wrappers/env vars (just like Foreman’s own `no-stdin.sh` and `foreman worker pass-env` in `foreman/worker/program.py`) rather than prompt notes.
- **Copy — SRE Alertmanager silences / runbooks:** Mandatory expiry on every temporary suppression/workaround (impossible to create without an end time), and runbooks attached to the specific service/resource with an owner and review date.
- **Avoid — Unreviewed auto-memory (Claude Code auto-memory, Cursor/Windsurf auto-memories):** Works for a human watching one interactive IDE; breaks repeatability, auditability, multi-worker consistency, and parallel isolation in an autonomous engine.
- **Avoid — Vector/LLM memory middleware (`mem0`, `Zep`, `LangMem`):** Non-deterministic retrieval, bad at supersession/negation, opaque audit trail. Deterministic scope matching + hard caps beats embedding retrieval here every time.
- **Takeaway from agent reflection literature (Reflexion, ExpeL, Voyager):** Grounded reflection helps *within* retries of one task (which Foreman already has via `carry_output` + session resume). Cross-task free-text reflection degrades as the buffer grows unless aggressively pruned or distilled into executable code/tooling (Voyager’s executable skills ≈ fixing the setup script).

---

## Comparison with Claude’s Current Thinking

### Where we agree
- **Fix-at-source first** (findings against setup, `AGENTS.md`, guide, or worker/resource config) so notes never become a graveyard of workarounds.
- **Keep backend auto-memory off** and **reject `mem0`-style vector memory**.
- **Small structured record**, deterministically selected by scope, tightly capped, recorded with the step’s assembled context digest.
- **Engine-derived failure patterns are later work** and carry stronger provenance than agent proposals.

### Where we disagree (and why I think my version holds up better)

1. **Auto-accepting agent notes while the owner is away ("a wrong operational note costs little").**
   - *Claude:* Auto-accept with an expiry, arguing a wrong operational note is low-cost compared to a wrong product statement.
   - *My disagreement:* Wrong—an auto-accepted note injected into every task in an overnight sprint has **high blast radius** (and can poison verification or persist prompt-injected bad behavior). Keep `human` as default; if a project opts into overnight auto-activation, activate only as a **quarantined `unverified_hint`** that (a) cites a real failed command from that run’s trace, (b) is framed as unverified and subordinate to checks, (c) is **never shown to reviewer roles**, and (d) expires within 24–48h / sprint end.

2. **Treating durable machine/resource facts and temporary workarounds as one lifecycle ("given across >N tasks → finding").**
   - *Claude:* One `note` record; any note shown across >N tasks becomes a finding to fix at source.
   - *My disagreement:* Durable facts about external systems or machines you don’t control (a Windows CAD path, a Ray cluster queue cap, a third-party API limit) *should* be shown across 50 tasks—turning them into findings after N tasks is pure spam. Separate durable entity **`fact`s** (human-owned, periodic confirmation, no auto-finding) from temporary **`advisory`s** (mandatory short TTL, auto-finding after N tasks when project/repo-scoped).

3. **Late-binding worker scope (concrete gap in Claude’s delivery sketch).**
   - *Claude:* Inject notes into the context sheet selected by *"the worker the step runs on"*.
   - *Codebase reality:* For an unpinned first step (`foreman/runner/worker_steps.py`), Foreman doesn’t know which worker will run the step when `foreman/engine/prompts.py` and `foreman/repo/context.py` run. You need both **`worker_label` scope** (known at dispatch) and **late-binding `worker_id` notes at `POST /worker/steps/{id}/acquire`** (`foreman/worker/program.py`), recording the final delivered digest there.

4. **Prompting agents with "what cost you time / what would have saved it" vs. an opt-in trace-grounded signal.**
   - *Claude:* Agent proposes a note answering those two questions in its report.
   - *My disagreement:* Making that part of the report invites LLM form-filling noise on every task. Make it a **capped opt-in signal** (`operational_note`), gated on an actual failing command in the trace.

5. **Scopes (`role` vs. `worker_label` + `backend`) and recurrence detection.**
   - *Claude:* Scopes include `step role`, omit `worker_label` and `backend`; assumes Foreman can detect *"whether the same stumble recurred anyway"*.
   - *My disagreement:* Drop `role` (put role guidance in role TOML); add `worker_label` (worker pools) and `backend` (replacing hard-coded `CODEX_POSTGRES_NOTE` in `foreman/engine/agent_step.py`). And be explicit that recurrence detection only works mechanically when a note carries a `command_signature`—otherwise add an explicit `note_refuted` signal and `rests_on` file-change staleness.

6. **Engine-derived remedy inference ("same command failing, then another command succeeding").**
   - *Claude:* Proposes deriving remedies from `(failed command -> succeeding command)` sequences later.
   - *My disagreement:* Succeeding commands in a coding session rarely prove a general workaround for an earlier failing command. Use cross-task observed failures (filtered to environment/invocation errors) to generate **engine-observed `finding`s** for humans to fix the environment—not auto-synthesized prompt advice.

---

## What I Did Not Read or Could Not Check

- Did not read the rest of `foreman/runner/claude_code.py` past line 300, `foreman/runner/codex.py` past line 150, `foreman/engine/agent_step.py` past line 250, `foreman/store/resources.py` past line 250, or `foreman/worker/program.py` lines 181–239 and 481–574 (including `_run_harness` and `foreman/worker/checkouts.py`), so I did not verify how `.foreman/context.md` is currently mirrored onto remote workers’ checkouts.
- Did not read `foreman/api/routers/workers.py`, `foreman/store/workers.py`, or `docs/directions/assay-and-foreman.md`.
- Did not inspect `git log` or any unmerged branches created since the first review; all claims about the agreed main design rely on the summary in `handoff/HANDOFF-2-lessons.md`.
