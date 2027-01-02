"""Typed model definitions for Foreman entities."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, Literal

from .blocks import Block
from .frozen import Frozen
from .rests_on import DocumentRef
from .policy import GATE_DECISIONS, POLICY_DECISIONS, POLICY_VALUES, is_valid_value

JsonDict = dict[str, Any]

ProjectMethodology = Literal["development"]
AutonomyLevel = Literal["directed", "supervised", "autonomous"]
GateStatus = Literal["pending", "accepted", "rejected", "dismissed"]
SprintStatus = Literal["planned", "active", "completed", "cancelled"]
SprintKind = Literal["sprint", "backlog"]
TaskStatus = Literal[
    "triage", "todo", "in_progress", "blocked", "done", "cancelled", "declined"
]
TaskType = Literal["feature", "fix", "refactor", "docs", "spike", "chore"]
RunStatus = Literal["pending", "running", "completed", "failed", "killed", "timeout"]

SPRINT_STATUSES: tuple[SprintStatus, ...] = (
    "planned",
    "active",
    "completed",
    "cancelled",
)
#: A sprint row is either a sprint or the project's backlog (ADR-0021). The
#: backlog is never listed, counted, activated or run as a sprint.
SPRINT_KINDS: tuple[SprintKind, ...] = ("sprint", "backlog")
BACKLOG_TITLE = "Backlog"
BACKLOG_GOAL = (
    "Work that is filed or accepted and not yet planned into a sprint. "
    "The engine never runs it."
)
TASK_STATUSES: tuple[TaskStatus, ...] = (
    # Work another system filed that a person has not yet accepted. The engine
    # never selects a `triage` task; `foreman task accept` moves it to `todo`.
    "triage",
    "todo",
    "in_progress",
    "blocked",
    "done",
    "cancelled",
    # Filed work a person declined. It stays in the backlog, kept for the
    # record, and is never planned or run (ADR-0021).
    "declined",
)

#: The statuses of a task that is finished: a sprint whose every task is in
#: one of them is ready to finish.
FINISHED_TASK_STATUSES: frozenset[str] = frozenset({"done", "cancelled"})


def sprint_ready_to_finish(status: str, task_counts: dict[str, int]) -> bool:
    """True when an active sprint has tasks and every one is finished."""

    total = sum(task_counts.values())
    finished = sum(task_counts.get(s, 0) for s in FINISHED_TASK_STATUSES)
    return status == "active" and total > 0 and finished == total
#: A backlog task's state as the API and the CLI name it, by task status.
BACKLOG_STATES: dict[str, str] = {
    "filed": "triage",
    "accepted": "todo",
    "declined": "declined",
}
TASK_TYPES: tuple[TaskType, ...] = (
    "feature",
    "fix",
    "refactor",
    "docs",
    "spike",
    "chore",
)

GATE_POLICY_NAMES: frozenset[str] = frozenset(GATE_DECISIONS)


def validate_executor_overrides(
    value: Any,
    *,
    valid_steps: set[str] | None = None,
) -> dict[str, Any]:
    """Validate and normalize a per-task executor-overrides object.

    Shape:

        {"models": {"<step>": "<model>", ...}, "ladder_start": "<model>",
         "gates": {"merge_approval": "human", ...},
         "policy": {"triage": "auto", "notification": "all", ...}}

    Unknown top-level keys are rejected. ``models`` keys are workflow step ids;
    when ``valid_steps`` is provided they are checked against it. ``policy``
    overrides any policy-matrix decision for this task; ``gates`` is the older
    gate-only form of the same thing and still overrides ``merge_approval``
    and ``plan_approval``. Raises ``ValueError`` on any violation.
    """

    if not isinstance(value, dict):
        raise ValueError("executor_overrides must be an object.")
    unknown = set(value) - {"models", "ladder_start", "gates", "policy"}
    if unknown:
        raise ValueError(f"Unknown executor_overrides keys: {sorted(unknown)}.")

    result: dict[str, Any] = {}
    gates = value.get("gates")
    if gates is not None:
        if not isinstance(gates, dict):
            raise ValueError("executor_overrides.gates must be an object.")
        normalized_gates: dict[str, str] = {}
        for policy, decision in gates.items():
            if not isinstance(policy, str) or policy not in GATE_POLICY_NAMES:
                raise ValueError(
                    f"Unknown gate policy {policy!r}; expected one of {sorted(GATE_POLICY_NAMES)}."
                )
            if decision not in ("auto", "human"):
                raise ValueError(
                    f"Gate policy {policy!r} must be 'auto' or 'human', got {decision!r}."
                )
            normalized_gates[policy] = decision
        if normalized_gates:
            result["gates"] = normalized_gates

    policy_overrides = value.get("policy")
    if policy_overrides is not None:
        if not isinstance(policy_overrides, dict):
            raise ValueError("executor_overrides.policy must be an object.")
        normalized_policy: dict[str, str] = {}
        for decision, decision_value in policy_overrides.items():
            if not isinstance(decision, str) or decision not in POLICY_VALUES:
                raise ValueError(
                    f"Unknown policy decision {decision!r}; expected one of "
                    f"{sorted(POLICY_DECISIONS)}."
                )
            if not is_valid_value(decision, decision_value):
                raise ValueError(
                    f"Policy {decision!r} must be one of "
                    f"{', '.join(POLICY_VALUES[decision])}, got {decision_value!r}."
                )
            normalized_policy[decision] = str(decision_value)
        if normalized_policy:
            result["policy"] = normalized_policy
    models = value.get("models")
    if models is not None:
        if not isinstance(models, dict):
            raise ValueError("executor_overrides.models must be an object.")
        normalized_models: dict[str, str] = {}
        for step, model in models.items():
            if not isinstance(step, str) or not isinstance(model, str) or not model:
                raise ValueError("executor_overrides.models must map step ids to model strings.")
            if valid_steps is not None and step not in valid_steps:
                raise ValueError(f"Unknown workflow step {step!r} in executor_overrides.models.")
            normalized_models[step] = model
        if normalized_models:
            result["models"] = normalized_models

    ladder_start = value.get("ladder_start")
    if ladder_start is not None:
        # The model a step starts on among its role's models; a number (a
        # position) is still read.
        if isinstance(ladder_start, bool) or not isinstance(ladder_start, (int, str)):
            raise ValueError("executor_overrides.ladder_start must be a model name.")
        if isinstance(ladder_start, str):
            ladder_start = ladder_start.strip()
            if not ladder_start:
                raise ValueError("executor_overrides.ladder_start must be a model name.")
        result["ladder_start"] = ladder_start

    return result
RUN_STATUSES: tuple[RunStatus, ...] = (
    "pending",
    "running",
    "completed",
    "failed",
    "killed",
    "timeout",
)


def utc_now_text() -> str:
    """Return a stable high-resolution UTC timestamp string for persisted records."""

    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def same_instant(first: object, second: object) -> bool:
    """Whether two stored times are the same instant, in whatever ISO 8601 form each is written.

    A time written as ``...Z`` and read back as ``...+00:00`` (a database that
    keeps instants, not text) is the same time.
    """

    if first == second:
        return True
    if not isinstance(first, str) or not isinstance(second, str):
        return False
    try:
        return datetime.fromisoformat(first.strip().replace("Z", "+00:00")) == datetime.fromisoformat(
            second.strip().replace("Z", "+00:00")
        )
    except ValueError:
        return False


AUTONOMY_LEVELS: tuple[AutonomyLevel, ...] = ("directed", "supervised", "autonomous")


@dataclass(slots=True)
class Project:
    """A tracked Foreman project."""

    id: str
    name: str
    repo_path: str
    workflow_id: str
    spec_path: str | None = None
    methodology: ProjectMethodology = "development"
    default_branch: str = "main"
    autonomy_level: AutonomyLevel = "supervised"
    settings: JsonDict = field(default_factory=dict)
    task_key_prefix: str = ""
    created_at: str = field(default_factory=utc_now_text)
    updated_at: str = field(default_factory=utc_now_text)


@dataclass(slots=True)
class Sprint:
    """A persisted sprint record."""

    id: str
    project_id: str
    title: str
    goal: str | None = None
    status: SprintStatus = "planned"
    order_index: int = 0
    created_at: str = field(default_factory=utc_now_text)
    started_at: str | None = None
    completed_at: str | None = None
    #: ``backlog`` for the project's one backlog (ADR-0021).
    kind: SprintKind = "sprint"
    #: The workflow the sprint names (ADR-0053 decision 1), or nothing: the
    #: project's ``sprint_workflow``. Read when the sprint is activated and
    #: its instance pins the definition; changed only before then.
    named_workflow: str | None = None

    @property
    def is_backlog(self) -> bool:
        return self.kind == "backlog"


@dataclass(slots=True)
class Task:
    """A persisted task record."""

    id: str
    sprint_id: str
    project_id: str
    title: str
    task_key: str = ""
    description: str | None = None
    status: TaskStatus = "todo"
    task_type: TaskType = "feature"
    priority: int = 0
    order_index: int = 0
    branch_name: str | None = None
    #: Foreman-owned checkout this task's agent steps run in, set on the
    #: task's first develop visit and cleared when the worktree is removed.
    worktree_path: str | None = None
    assigned_role: str | None = None
    acceptance_criteria: str | None = None
    #: The documents of the repository the work rests on, each with the
    #: default branch's commit at the time it was named (ADR-0041 section 6).
    rests_on: list[DocumentRef] = field(default_factory=list)
    #: Names of the labels the task carries. The project's ``labels`` setting
    #: names the labels a task may be given; a task keeps one the project
    #: stops naming (ADR-0041 section 1).
    labels: list[str] = field(default_factory=list)
    #: The files a freezing step froze, and what changed of them since
    #: (ADR-0041 section 3). Owned by the engine.
    frozen: Frozen = field(default_factory=Frozen)
    #: The frozen record as this object last read it from the store, or wrote
    #: it: the engine's save merges what a person changed since (an acceptance)
    #: with its own change instead of writing it over. ``None``: never read.
    frozen_read: Frozen | None = field(default=None, compare=False, repr=False)
    blocked_reason: str | None = None
    #: Why the task is blocked, on record (``domain/blocks.py``): written by
    #: whoever blocks it, read by every reader; ``None`` when it is not
    #: blocked (or was blocked before blocks were recorded).
    block: Block | None = None
    created_by: str = "human"
    #: The person responsible for the task, or nothing: the project's owners
    #: (ADR-0050 section 3). Written when the task is made, and changed only
    #: by ``set_task_responsible``.
    responsible_id: str | None = None
    #: The workflow the task names (ADR-0053 decision 1), or nothing: the
    #: first of the project's ``workflow_rules`` that matches it, else the
    #: project's. Read when its instance is created; written when the task is
    #: made, and changed only by ``set_task_named_workflow`` before then.
    named_workflow: str | None = None
    depends_on_task_ids: list[str] = field(default_factory=list)
    #: The step the task is at; changed only by ``domain/transitions.py``
    #: ``move_task``, which queues the move's transition on ``pending_moves``.
    workflow_current_step: str | None = None
    workflow_carried_output: str | None = None
    #: Moves made in memory and not yet written: the store writes them with
    #: the step, in one transaction, and empties the list (ADR-0053 decision 2).
    pending_moves: list[Any] = field(default_factory=list, compare=False, repr=False)
    #: Facts of its steps recorded in memory and not yet written: the store
    #: writes them with the task, in the transaction of its moves, and empties
    #: the list (``domain/facts.py``, ADR-0053 decision 3).
    pending_facts: list[Any] = field(default_factory=list, compare=False, repr=False)
    #: Events that announce what the task's next write makes so (a task
    #: done): the store writes them with the task, in the transaction of its
    #: status and moves, or not at all when that write is not made (the task
    #: was cancelled), and empties the list.
    pending_events: list[Any] = field(default_factory=list, compare=False, repr=False)
    #: Whether this object was read from the store. One that was writes its
    #: step only with its moves; one made whole in memory (a new task, or a
    #: record written over whole) writes the step it holds.
    read_from_store: bool = field(default=False, compare=False, repr=False)
    #: The step a write-scoped role is running and the task branch's head when
    #: it began; set right before the step runs, cleared once its checks have
    #: run and wherever the resume point is cleared (every block and unblock),
    #: kept when the step is cut off so its resume is checked from it.
    step_start_step: str | None = None
    step_start_head: str | None = None
    #: The uncommitted files (path to content hash) the worktree held when that step began.
    step_start_dirty: dict[str, str] | None = None
    #: The cap's count of each step: how many of its visits count against
    #: ``max_visits`` and ``max_step_visits``. Given back (a question, a
    #: quota, an interrupt on request) and set back (an unblock after a cap,
    #: ``--reset-visits``, a restart), so it is not what a visit is known by.
    step_visit_counts: dict[str, int] = field(default_factory=dict)
    #: The number of each step's latest visit (FOR-F120): one more each time
    #: the engine enters the step, never given back, set back or reused, so
    #: ``(step, visit)`` names one visit for the task's whole life. The
    #: number its moves and facts are written under (``visit_number``).
    step_visit_numbers: dict[str, int] = field(default_factory=dict)
    #: Failures of a step's own work, per step and model:
    #: ``{"develop": {"claude-sonnet-5-5": 2}}``. Decides when the step moves
    #: up its role's models (ADR-0041); unlike the visit counts it is not
    #: reset by a restart or a conflict send-back.
    step_failures: dict[str, dict[str, int]] = field(default_factory=dict)
    executor_overrides: dict[str, Any] = field(default_factory=dict)
    completion_evidence: CompletionEvidence | None = None
    #: Where the task came from when another system filed it through the
    #: intake API: the calling system, its own identifier for the work, a link
    #: back to it, and who reported it there. All None for tasks a person
    #: created through the CLI or the dashboard.
    source_system: str | None = None
    source_ref: str | None = None
    source_url: str | None = None
    reporter: str | None = None
    created_at: str = field(default_factory=utc_now_text)
    started_at: str | None = None
    completed_at: str | None = None
    #: A user's pause (ADR-0043): when, by whom, and whether the running step
    #: finishes first (``finish_step``) or is cut (``now``, a Stop). Only a
    #: user's Pause, Stop and Resume write these; the engine reads them.
    paused_at: str | None = None
    paused_by: str | None = None
    pause_mode: str | None = None
    #: A user's Block of a task whose step was running: the reason, kept
    #: until the step ends and the engine blocks the task with it.
    block_requested: str | None = None
    #: The record the waiting Block is applied with (a person's, with what the
    #: checks of a cut-off step found).
    requested_block: Block | None = None

    def visit_number(self, step: str | None) -> int | None:
        """The number of ``step``'s latest visit, or None before its first."""

        number = self.step_visit_numbers.get(step) if step else None
        return int(number) if number else None

    @property
    def owner_kind(self) -> str:
        """The kind of owner a task's workflow instance has (``domain/transitions.py``)."""

        return "task"

    @property
    def owner_id(self) -> str:
        return self.id

    def start_visit(self, step: str) -> int:
        """Number a new visit of ``step``: one more than any before it."""

        number = (self.visit_number(step) or 0) + 1
        self.step_visit_numbers = {**self.step_visit_numbers, step: number}
        return number

    def clear_step_start(self) -> None:
        """Forget where the last scoped step began (its head and loose files).

        Done wherever the resume point is cleared: nothing resumes that step,
        so a later visit of the same step must start from its own head.
        """

        self.step_start_step = None
        self.step_start_head = None
        self.step_start_dirty = None


@dataclass(slots=True, frozen=True)
class TokenUsage:
    """Where one run's tokens went, as the backend reported them.

    ``input`` and ``output`` are freshly processed tokens. ``cache_read`` is
    context served from the prompt cache and ``cache_creation`` is context
    written to it; on a long agent session these dwarf the other two, and
    they are billed (or counted against a subscription) at different rates,
    so they are kept apart rather than summed into one number.
    """

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_creation: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_creation

    def as_dict(self) -> dict[str, int]:
        return {
            "input": self.input,
            "output": self.output,
            "cache_read": self.cache_read,
            "cache_creation": self.cache_creation,
        }

    @classmethod
    def from_mapping(cls, value: Any) -> "TokenUsage | None":
        """Build from a payload mapping; ``None`` when it carries no usage."""

        if not isinstance(value, dict):
            return None

        def count(key: str) -> int:
            raw = value.get(key)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return 0
            return max(int(raw), 0)

        return cls(
            input=count("input"),
            output=count("output"),
            cache_read=count("cache_read"),
            cache_creation=count("cache_creation"),
        )


@dataclass(slots=True)
class Run:
    """A persisted agent run, of a task or of a sprint's workflow instance.

    A run belongs to a task (``task_id``) or to the workflow instance a
    sprint owns (``instance_id``, no task). A task's run carries its task's
    instance too, from when the instance started; one recorded before has
    none (ADR-0053, FOR-278).
    """

    id: str
    task_id: str | None
    project_id: str
    role_id: str
    workflow_step: str
    agent_backend: str
    status: RunStatus = "pending"
    outcome: str | None = None
    outcome_detail: str | None = None
    model: str | None = None
    session_id: str | None = None
    branch_name: str | None = None
    # The task branch's head when an agent run finished; None for runs that
    # have no branch to read (system runs, a branch that no longer exists).
    commit_sha: str | None = None
    # The record the role declared and the step returned (ADR-0042):
    # ``{"kind": ..., "fields": {...}}``; None for a role that declares none.
    record: dict[str, Any] | None = None
    # True when Foreman refused this run's verdict and asked again (an
    # approval of a diff it had not read): the run's outcome still says what
    # the agent answered, but the verdict is not a review that counts.
    verdict_refused: bool = False
    #: The version of its role's definition it ran with: the SHA-256 of the
    #: role's text (``definitions.roles.role_digest``, ADR-0053 decision 1).
    #: None for a built-in step, and for a run recorded before it was kept.
    role_digest: str | None = None
    #: The workflow instance the run belongs to: its task's, or a sprint's
    #: (then ``task_id`` is None). None for a run recorded before its task's
    #: instance started; the store fills a task's in when it writes the run.
    instance_id: str | None = None
    #: The text the server handed over for the run's first attempt: the one
    #: ``step.given``'s digest is of. Nothing said after the hand-over changes
    #: it: a worker's added note is its word, ``step.added`` (FOR-298).
    prompt_text: str | None = None
    #: The whole prompt the step starts with instead when the backend refuses
    #: the session it resumes: the one ``step.given``'s ``fallback`` digest is
    #: of. None when the step has none.
    fallback_text: str | None = None
    cost_usd: float = 0.0
    # The backend's running total for the run's session when the run ended.
    # A backend that carries cost across a resumed session reports this, not
    # the run's own cost; ``cost_usd`` is the difference from the run before.
    session_cost_usd: float | None = None
    # Fresh input plus output tokens; the cache split is in ``token_usage``.
    token_count: int = 0
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    duration_ms: int | None = None
    retry_count: int = 0
    failure_type: str | None = None  # e.g. 'preflight', 'infrastructure', 'policy', 'gate'
    started_at: str | None = None
    completed_at: str | None = None
    created_at: str = field(default_factory=utc_now_text)


@dataclass(slots=True)
class DecisionGate:
    """A persisted decision gate raised when the agent detects a sprint ordering conflict."""

    id: str
    project_id: str
    sprint_id: str
    conflict_description: str
    suggested_order: list[str] = field(default_factory=list)
    suggested_reason: str = ""
    status: GateStatus = "pending"
    raised_at: str = field(default_factory=utc_now_text)
    resolved_at: str | None = None
    resolved_by: str | None = None


@dataclass(slots=True)
class HumanGateDecision:
    """A durable record of one human decision at a workflow gate."""

    id: str
    task_id: str
    project_id: str
    workflow_step: str
    decision: str  # 'approve', 'deny', or 'steer'
    note: str | None = None
    decided_by: str = "human"
    decided_at: str = field(default_factory=utc_now_text)
    run_id: str | None = None
    # The version it was made on (``domain.gate_version``); None before it was kept.
    branch_sha: str | None = None
    base_sha: str | None = None
    plan_fingerprint: str | None = None
    plan_run_id: str | None = None
    version_named: bool = False


@dataclass(slots=True, frozen=True)
class CompletionEvidence:
    """Structured evidence summary for a task completion decision.

    Bundles acceptance-criteria text, branch diff context, changed files,
    agent outputs, and built-in test results so downstream review
    (human or automated) can assess whether the implementation actually
    satisfies the task intent — not just whether the developer marked
    it done or the reviewer approved it.

    New fields added for audit-ready proof object:
    - base_sha / head_sha / merge_base_sha: git positional reference
    - commit_count: commits in the branch
    - test_command / test_exit_code: structured test record
    - review_outcome / security_review_outcome: reviewer verdicts
    - criteria_checklist: per-criterion addressed status
    - proof_status: pending | passed | failed
    - failure_reasons: reasons for failure (when proof_status=failed)
    """

    task_id: str
    task_title: str
    acceptance_criteria: str
    criteria_count: int = 0
    criteria_addressed: int = 0
    criteria_partially_addressed: int = 0
    changed_files: tuple[str, ...] = ()
    diff_context_lines: int = 0
    branch_diff_stat: str = ""
    agent_outputs: tuple[str, ...] = ()
    builtin_test_result: str = ""
    builtin_test_passed: bool = False
    builtin_test_detail: str = ""
    built_at: str = field(default_factory=utc_now_text)
    # Git positional reference
    base_sha: str = ""
    head_sha: str = ""
    merge_base_sha: str = ""
    commit_count: int = 0
    # Structured test record
    test_command: str = ""
    test_exit_code: int | None = None
    # passed | failed | not_run | stale | uncommitted. "stale" means the tests
    # ran, but on a commit that is no longer the head of the task branch;
    # "uncommitted" that they ran at the head in a tree that was not that
    # commit alone, so the result is not the commit's.
    tests_status: str = "not_run"
    tested_sha: str = ""
    test_duration_seconds: float | None = None
    # In plain words, that the same command had failed on this commit before it
    # passed, and which tests changed their answer (``tests.passed_later``);
    # empty for a plain pass.
    tests_passed_later: str = ""
    # In plain words, whether the test checks of the task's plan are in the test
    # report as passed (``tests.plan_checks``); empty when the plan has none.
    tests_plan_checks: str = ""
    # In plain words, whether those checks were shown to fail before the work
    # started, each with its failure's text (``tests.plan_checks_before``);
    # empty when the plan has none.
    plan_checks_before: str = ""
    # Review outcomes and the branch head each reviewer looked at.
    review_outcome: str = ""
    reviewed_sha: str = ""
    # The approving code review judged other acceptance criteria than the task had.
    review_criteria_changed: bool = False
    security_review_outcome: str = ""
    security_reviewed_sha: str = ""
    # Criteria checklist: list of {criterion, status, evidence}
    # status: "covered" when an approving code review of the branch head
    # covers it, "unverified" until then. Evidence recorded before 2026-11-19
    # may say "passed", "partial" or "failed", from the removed criteria judge.
    criteria_checklist: tuple[dict[str, str], ...] = field(default_factory=tuple)
    # Proof status
    proof_status: str = "pending"
    failure_reasons: tuple[str, ...] = field(default_factory=tuple)
    # What has not happened yet (tests not run, review not given). Proof is
    # "pending" while this is non-empty and nothing has failed.
    outstanding: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "CompletionEvidence":
        """Build evidence from stored JSON, ignoring fields this version dropped.

        Evidence saved before ADR-0018 carries a numeric score and a verdict,
        and evidence saved before 2026-11-19 names the criteria judge
        (``judged_by``); those keys are skipped rather than failing the load
        of the task.
        """

        known = {item.name for item in fields(cls)}
        values = {key: value for key, value in data.items() if key in known}
        for name in (
            "changed_files",
            "agent_outputs",
            "criteria_checklist",
            "failure_reasons",
            "outstanding",
        ):
            if name in values and isinstance(values[name], list):
                values[name] = tuple(values[name])
        if "tests_status" not in values and values.get("builtin_test_result"):
            # Older evidence recorded the result without a status or a commit.
            values["tests_status"] = (
                "passed" if values.get("builtin_test_passed") else "failed"
            )
        return cls(**values)

    def tests_line(self) -> str:
        """Say what is known about the test run, in one line."""

        if self.tests_status == "not_run":
            return "Tests: not run"
        at = f" at {self.tested_sha[:8]}" if self.tested_sha else ""
        if self.tests_status == "stale":
            return (
                f"Tests: ran{at} (exit {self.test_exit_code}), but the branch is now "
                f"at {self.head_sha[:8]}"
            )
        if self.tests_status == "uncommitted":
            return (
                f"Tests: ran{at} (exit {self.test_exit_code}), but with uncommitted "
                "changes: not a result of the commit"
            )
        line = f"Tests: {self.tests_status}{at} (exit {self.test_exit_code})"
        return ". ".join([line, *([said] if (said := self._tests_said()) else [])])

    def _tests_said(self) -> str:
        """What is known of the test run beside its result: the plan's checks, a failure before it."""

        return " ".join(text for text in (self.tests_plan_checks, self.tests_passed_later) if text)

    def review_line(self) -> str:
        """Say what is known about code review, in one line."""

        if not self.review_outcome:
            return "Code review: none yet"
        at = f" at {self.reviewed_sha[:8]}" if self.reviewed_sha else ""
        of = ", of acceptance criteria that have changed since" if self.review_criteria_changed else ""
        return f"Code review: {self.review_outcome}{at}{of}"

    @property
    def review_covers_criteria(self) -> bool:
        """Whether an approving code review of the branch head covers the criteria."""

        stale = bool(self.reviewed_sha and self.head_sha and self.reviewed_sha != self.head_sha)
        return self.review_outcome == "approve" and not stale and not self.review_criteria_changed

    def criteria(self) -> tuple[dict[str, str], ...]:
        """The criteria checklist as it reads today.

        Evidence recorded before 2026-11-19 says ``unverified`` for a criterion
        no judge looked at, even where an approving review of the head covered
        it; such a criterion reads as ``covered``.
        """

        if not self.review_covers_criteria:
            return tuple(dict(item) for item in self.criteria_checklist)
        return tuple(
            {**item, "status": "covered"} if item.get("status") == "unverified" else dict(item)
            for item in self.criteria_checklist
        )

    def criteria_line(self) -> str:
        """Say whether an approving code review covers the criteria."""

        if not self.criteria_count:
            return "Acceptance criteria: none defined"
        if self.criteria_addressed >= self.criteria_count or self.review_covers_criteria:
            return f"Acceptance criteria: {self.criteria_count}, covered by the approving code review"
        return f"Acceptance criteria: {self.criteria_count}, covered once code review approves"

    def __str__(self) -> str:
        parts = [
            f"Branch head: {self.head_sha[:8]}" if self.head_sha else None,
            self.tests_line(),
            self.plan_checks_before or None,
            self.review_line(),
            (
                f"Security review: {self.security_review_outcome}"
                + (f" at {self.security_reviewed_sha[:8]}" if self.security_reviewed_sha else "")
                if self.security_review_outcome
                else None
            ),
            self.criteria_line(),
            f"Changed files: {', '.join(self.changed_files)}" if self.changed_files else "Changed files: (none)",
            f"Branch diff: {self.branch_diff_stat}" if self.branch_diff_stat else None,
            f"Failed: {'; '.join(self.failure_reasons)}" if self.failure_reasons else None,
            f"Outstanding: {'; '.join(self.outstanding)}" if self.outstanding else None,
            f"Criteria text: {self.acceptance_criteria[:300]!r}" if self.acceptance_criteria else None,
        ]
        return "\n".join(p for p in parts if p is not None)


@dataclass(slots=True)
class Event:
    """A persisted structured event: of a run, of a sprint, or of the project.

    An event belongs to one owner (ADR-0037): a run of a task (``run_id`` and
    ``task_id`` set), a run of a sprint's workflow instance (``run_id`` and
    ``instance_id`` set, no task), a sprint (``sprint_id`` set: it started, finished, is
    ready to finish, was tagged), or the project (none set: a command that
    names no task, a pruning), or a finding (``finding_id`` set: it was
    reported, seen again or decided).
    """

    id: str
    run_id: str | None
    task_id: str | None
    project_id: str
    event_type: str
    timestamp: str = field(default_factory=utc_now_text)
    role_id: str | None = None
    payload: JsonDict = field(default_factory=dict)
    sprint_id: str | None = None
    #: A finding's own record (ADR-0045): no run, task or sprint.
    finding_id: str | None = None
    #: The workflow instance it belongs to: its task's (filled in by the
    #: store from the task), or a sprint's for an event of a sprint's run.
    instance_id: str | None = None
    #: The event's number in its project, taken when it was first written (0 until then).
    #: Numbers commit in order, so a reader that has the last one has skipped none.
    seq: int = 0


#: A manager's proposal (ADR-0022): waiting for a person, or decided.
PROPOSAL_STATES: tuple[str, ...] = ("proposed", "confirmed", "declined", "failed")


@dataclass(slots=True)
class Proposal:
    """Changes proposed for one project, applied when a person confirms.

    While a mandate runs, one whose operations the manager may decide alone is
    applied at once instead (``Proposals.settle``).

    ``operations`` is the ordered list of operations (see
    ``foreman.manager.proposals``); ``leaves`` the task ids it deliberately leaves
    where they are; ``names`` the titles and keys of what it names, as they
    were when proposed. ``outcome`` says, once decided, what was applied and,
    for ``failed``, which operation was refused and why.
    """

    id: str
    project_id: str
    proposed_by: str
    reason: str
    operations: list[dict[str, Any]]
    state: str = "proposed"
    leaves: list[str] = field(default_factory=list)
    names: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    turn_id: str | None = None
    created_at: str = field(default_factory=lambda: utc_now_text())
    decided_by: str | None = None
    decided_at: str | None = None
    outcome: dict[str, Any] = field(default_factory=dict)
    #: The id of the person the manager proposed this for: whose message it
    #: answered (ADR-0050 section 4). Nothing for a proposal a person wrote.
    #: One applied under a mandate is for the person who gave the mandate.
    on_behalf_of: str | None = None
    #: The mandate it was applied under, by the manager itself; else nothing.
    mandate_id: str | None = None
    #: Under a mandate, what made it wait for a person: ``index`` and ``kind``
    #: of the operation (None when it is the mandate itself) and ``why``.
    waits: dict[str, Any] | None = None


@dataclass(slots=True)
class ApiToken:
    """A project API token, as persisted -- the secret is never in this record.

    ``token_hash`` is the SHA-256 of the secret (``foreman.domain.api_tokens``). The
    secret exists only in the response to ``create_api_token`` and in whatever
    the operator pasted it into.
    """

    id: str
    project_id: str
    name: str
    token_hash: str
    scopes: list[str] = field(default_factory=lambda: ["intake"])
    created_by: str = "human"
    #: The person its filed work is the responsibility of, or nothing: the
    #: project's owners (ADR-0050 section 3).
    responsible_id: str | None = None
    created_at: str = field(default_factory=utc_now_text)
    last_used_at: str | None = None
    revoked_at: str | None = None

    @property
    def is_active(self) -> bool:
        """True while the token can still authenticate a request."""

        return self.revoked_at is None

    def has_scope(self, scope: str) -> bool:
        """True when this token carries ``scope``."""

        return scope in self.scopes


@dataclass(slots=True)
class NotificationDestination:
    """Somewhere a project wants to be told what the engine is doing.

    ``kind`` selects the transport (``webhook`` today) and ``target`` is the
    address that transport understands -- a URL, for a webhook. Per-kind
    options live in ``config``: a webhook reads ``headers`` and
    ``secret_env``, the name of an environment variable holding the key its
    payload signature is computed with. Secrets are named here, never stored
    here, so a copied database carries no credential.
    """

    id: str
    project_id: str
    name: str
    target: str
    kind: str = "webhook"
    config: JsonDict = field(default_factory=dict)
    enabled: bool = True
    created_at: str = field(default_factory=utc_now_text)
    updated_at: str = field(default_factory=utc_now_text)


NotificationStatus = Literal["pending", "delivered", "failed"]


@dataclass(slots=True)
class NotificationDelivery:
    """One notification owed to one destination, and how that has gone.

    The row is written when the engine decides something is worth announcing
    and updated by whichever process later drains the queue. It is the audit
    record as well as the work item: a ``failed`` row keeps the last error and
    the attempt count, which is what "the destination was unreachable" looks
    like after the fact.
    """

    id: str
    project_id: str
    destination_id: str
    kind: str
    payload: JsonDict = field(default_factory=dict)
    task_id: str | None = None
    event_id: str | None = None
    status: NotificationStatus = "pending"
    attempts: int = 0
    max_attempts: int = 5
    next_attempt_at: str = field(default_factory=utc_now_text)
    last_error: str | None = None
    created_at: str = field(default_factory=utc_now_text)
    updated_at: str = field(default_factory=utc_now_text)
    delivered_at: str | None = None


LeaseStatus = Literal["active", "released", "expired"]


@dataclass(slots=True)
class Lease:
    """A persisted lease on a project resource (task, run, etc.)."""

    id: str
    project_id: str
    resource_type: str
    resource_id: str
    holder_id: str
    lease_token: str
    fencing_token: int = 1
    status: LeaseStatus = "active"
    acquired_at: str = field(default_factory=utc_now_text)
    heartbeat_at: str = field(default_factory=utc_now_text)
    expires_at: str = field(default_factory=utc_now_text)
    released_at: str | None = None
    #: For a resource's lease (ADR-0051 decision 9): the task whose step holds
    #: it (None for a sprint's step), its workflow instance, and that step's
    #: run once it has one.
    task_id: str | None = None
    run_id: str | None = None
    #: For a resource's lease: ``step`` when a step holds it, ``command``
    #: when an agent holds it for one command (``foreman resource hold``), and
    #: then the time by which it is given back, whatever its renewals.
    hold_kind: str = "step"
    limit_at: str | None = None
    instance_id: str | None = None


#: ``pause``, ``resume`` and ``stop_task`` were retired by ADR-0043: a user's
#: holds are on the work now. They stay in the vocabulary because old rows
#: carry them; a worker rejects any it finds, saying where they went.
#: ``retry`` lifts a resident engine's wait for a backend's usage window.
EngineCommandName = Literal[
    "pause", "resume", "run_task", "stop_task", "steer_task", "retry", "shutdown"
]
EngineCommandStatus = Literal["pending", "acknowledged", "completed", "rejected"]

ENGINE_COMMANDS: tuple[EngineCommandName, ...] = (
    "pause",
    "resume",
    "run_task",
    "stop_task",
    "steer_task",
    "retry",
    "shutdown",
)
ENGINE_COMMAND_STATUSES: tuple[EngineCommandStatus, ...] = (
    "pending",
    "acknowledged",
    "completed",
    "rejected",
)

#: Commands that only mean something to an engine that is actually resident.
#: A `shutdown` or a `steer_task` queued while nothing was running describes
#: an intent about a process that no longer exists, so a starting engine
#: rejects them rather than applying them to itself. `run_task` describes
#: work, and work outlives the process, so a starting engine honours it.
#: A `retry` lifts a wait that only a resident engine keeps; a starting
#: engine has none, and tries the agent steps anyway.
#: (The retired `pause` and `stop_task` are rejected here too.)
ENGINE_COMMANDS_NEEDING_A_RESIDENT_ENGINE: tuple[EngineCommandName, ...] = (
    "pause",
    "stop_task",
    "steer_task",
    "retry",
    "shutdown",
)


@dataclass(slots=True)
class EngineCommand:
    """One durable control instruction addressed to a project's engine.

    Rows are written by anything that wants to steer the engine — the CLI, the
    dashboard, an API caller — and consumed by whichever `foreman serve`
    process holds the project engine lock. The lifecycle is
    ``pending`` -> ``acknowledged`` (the engine has picked it up) ->
    ``completed`` or ``rejected`` (with ``result_detail`` saying why).
    """

    id: str
    project_id: str
    command: EngineCommandName
    requested_by: str
    task_id: str | None = None
    status: EngineCommandStatus = "pending"
    requested_at: str = field(default_factory=utc_now_text)
    acknowledged_at: str | None = None
    completed_at: str | None = None
    result_detail: str | None = None
    #: The backend a ``retry`` names (``codex``, ``claude_code``); None lifts
    #: the wait of every backend.
    backend: str | None = None


#: The wait kept when a spent usage window came without the backend it is
#: for: it holds every backend's steps, as one wait did before ADR-0051.
EVERY_BACKEND = "every backend"


@dataclass(slots=True, frozen=True)
class BackendWait:
    """A backend whose usage window is spent, as the resident engine waits for it.

    The resident engine holding the project keeps one wait per backend
    (ADR-0051): until ``until_at`` it starts no step of that backend, and
    steps of other backends go on. The engine publishes its waits here so
    `foreman engine status` can name them; they are its own (``holder_id``),
    and a starting engine clears what an engine before it left.
    """

    project_id: str
    backend: str
    holder_id: str
    #: When the engine tries the backend again (UTC, ISO 8601).
    until_at: str
    #: The reset time the backend reported, when it reported one.
    retry_after: str | None
    detail: str
    recorded_at: str


@dataclass(slots=True, frozen=True)
class EngineLockView:
    """A read-only, token-free view of the engine lease on one project.

    The lease token is deliberately absent: this view exists so operators and
    the dashboard can see *who* holds a project and *how fresh* that hold is,
    and neither needs the secret that would let them release it.
    """

    project_id: str
    holder_id: str
    acquired_at: str
    heartbeat_at: str
    expires_at: str

    def is_expired(self, now: datetime | None = None) -> bool:
        """True when the lease has outlived its expiry and no engine renewed it."""

        expiry = _parse_timestamp(self.expires_at)
        if expiry is None:
            return False
        return (now or datetime.now(timezone.utc)) > expiry

    def heartbeat_age_seconds(self, now: datetime | None = None) -> float | None:
        """Seconds since the holder last renewed, or None if unparseable."""

        beat = _parse_timestamp(self.heartbeat_at)
        if beat is None:
            return None
        return max(0.0, ((now or datetime.now(timezone.utc)) - beat).total_seconds())


def _parse_timestamp(value: str | None) -> datetime | None:
    """Parse a persisted UTC timestamp, tolerating a missing or odd value."""

    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
