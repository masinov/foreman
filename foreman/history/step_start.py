"""A stored step start is never dropped unchecked (ADR-0041 section 5).

A step that keeps checks (a write scope, frozen files) has its start noted on
the task: the branch head and the loose files it began with. The checks run
when the step ends and consume the start. A step that was cut off (a pause, a
restart, a lost lease) leaves it, and anything that would clear it first runs
the same checks on that range here: a person's Block, a cap, limit or
models-exhausted block, an unblock, a cancel, a mark done, a reopen, and the
block for an error. If they find something, the task is blocked with that
reason, added to any other; if a check cannot run, the task is blocked saying
so and the start is kept, so the next attempt checks it again. Never a silent
pass, and never a trap: a worktree that is gone has no loose files, so its
commits are checked alone, and a person may accept a range that still cannot
be checked (an Unblock that tries again, a cancel, a mark done or a reopen), which is
recorded as accepted unchecked (sprint 70 review).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..definitions.layers import project_definitions
from ..definitions.roles import RoleDefinition
from ..definitions.task_workflow import task_workflow
from ..definitions.workflows import WorkflowDefinition
from ..domain.blocks import Block
from ..domain.models import Project, Run, Task
from ..history.records import RunRecords
from ..store import ForemanStore
from .frozen import TOUCHED_EVENT, FrozenChange, needs_head, settle_frozen
from .write_scope import check_write_scope, needs_check

#: The event a check that could not run is recorded as.
UNCHECKED_EVENT = "engine.step_start_unchecked"
VIOLATION_EVENT = "engine.write_scope_violation"

#: The words a reason for a range that could not be checked carries.
UNCHECKED_WORDS = "its range could not be checked"

#: The outcome a step that was cut off is accounted with: not an error, so it freezes.
CUT_OFF_OUTCOME = "cut_off"


@dataclass(frozen=True, slots=True)
class StartAccount:
    """What the checks of a cut-off step's range found."""

    #: Why the task is blocked; ``None`` when the range is clean (or only froze files).
    reason: str | None = None
    #: The events to record, each an event type and its payload.
    events: tuple[tuple[str, dict[str, object]], ...] = ()
    #: Freezes the range made: recorded in the Activity, not a reason to block.
    recorded: tuple[FrozenChange, ...] = field(default_factory=tuple)
    #: True when a check could not run (the start is kept), not when it found something.
    unchecked: bool = False

    @property
    def violation(self) -> dict[str, object] | None:
        """The write outside the role's scope the checks found, or None."""

        return next((dict(payload) for kind, payload in self.events if kind == VIOLATION_EVENT), None)

    def on(self, block: Block) -> Block:
        """``block`` with what these checks found added to its record."""

        if not self.unchecked and self.violation is None:
            return block
        return block.with_account(unchecked=self.unchecked, violation=self.violation)


def account_for_step_start(
    store: ForemanStore,
    project: Project | None,
    task: Task,
    *,
    roles: dict[str, RoleDefinition] | None = None,
    workflows: dict[str, WorkflowDefinition] | None = None,
    step_ended: bool = False,
) -> StartAccount | None:
    """Run the checks of the step whose start is stored on ``task``, then drop the start.

    ``None`` when the task has no stored start. ``task`` is changed in place
    (its frozen files, its start): the caller saves it, and records what is
    returned. The start is kept when a check could not run. ``step_ended`` is for a
    step that ended and was refused (its plan, a leak): it froze nothing, as when
    the engine blocks it before the freeze, and the reason says it ended, not
    that it was cut off. The definitions given are the engine's own; otherwise
    they are the project's, read here, so that a definition that does not load
    is a check that could not run.
    """

    step = task.step_start_step
    if step is None or task.step_start_head is None:
        return None
    how = "ended and was refused" if step_ended else "was cut off"
    try:
        return _account(store, project, task, step, roles, workflows, not step_ended, how)
    except Exception as exc:  # noqa: BLE001 - whatever stops a check is a block, not a pass
        reason = (
            f"Step {step!r} {how} and {UNCHECKED_WORDS} ({exc}); "
            "the task is blocked until it can be. Unblocking tries the check again and, "
            "if it still cannot run, accepts the range unchecked."
        )
        return StartAccount(
            reason=reason,
            unchecked=True,
            events=((UNCHECKED_EVENT, {"step": step, "detail": reason, "error": str(exc)}),),
        )


def _account(
    store: ForemanStore,
    project: Project | None,
    task: Task,
    step: str,
    roles: dict[str, RoleDefinition] | None,
    workflows: dict[str, WorkflowDefinition] | None,
    may_freeze: bool,
    how: str,
) -> StartAccount | None:
    if project is None or not task.branch_name:
        # Nothing to run the checks on.
        task.clear_step_start()
        return None
    if roles is None or workflows is None:
        definitions = project_definitions(store, project.id)
        roles, workflows = definitions.roles, definitions.workflows
    workflow = task_workflow(store, task, roles=roles, workflows=workflows, project=project)
    step_def = workflow.get_step(step) if workflow is not None else None
    role = roles.get(step_def.role) if step_def is not None else None
    if step_def is None or role is None or step_def.role.startswith("_builtin:"):
        # The step declares nothing to check any more.
        task.clear_step_start()
        return None
    before = task.step_start_head or None
    freezes = bool(step_def.freeze) and may_freeze
    events: list[tuple[str, dict[str, object]]] = []
    reasons: list[str] = []
    recorded: list[FrozenChange] = []
    violation = None
    if needs_check(role):
        violation = check_write_scope(
            project.repo_path,
            role=role,
            step=step,
            branch=task.branch_name,
            default_branch=project.default_branch,
            before=before,
            # A worktree that is gone holds no loose files: the commits are checked alone.
            worktree_path=task.worktree_path if task.worktree_path and Path(task.worktree_path).is_dir() else None,
            dirty_before=task.step_start_dirty,
            exempt=task.frozen.files,
        )
    if violation is not None:
        reasons.append(violation.reason)
        events.append((VIOLATION_EVENT, dict(violation.payload)))
    elif needs_head(task, freezes=freezes):
        # As after a step: one that was blocked on its scope froze nothing.
        changed = settle_frozen(
            project.repo_path,
            task,
            step=step,
            freezes=freezes,
            outcome=CUT_OFF_OUTCOME,
            before=before,
            default_branch=project.default_branch,
        )
        if changed is not None and changed.event_type == TOUCHED_EVENT:
            reasons.append(f"Step {step!r} {how}, and {changed.line[0].lower()}{changed.line[1:]}.")
            events.append((TOUCHED_EVENT, {**changed.payload, "reason": changed.line}))
        elif changed is not None:
            recorded.append(changed)
    task.clear_step_start()
    return StartAccount(
        reason=" ".join(reasons) if reasons else None,
        events=tuple(events),
        recorded=tuple(recorded),
    )


def record_account(records: RunRecords, task: Task, run: Run, account: StartAccount, reason: str | None) -> None:
    """Record what the checks found on the run that blocks the task, and the freezes they made."""

    for event_type, payload in account.events:
        records.emit_event(run, event_type, {**payload, "detail": reason})
    for change in account.recorded:
        recorded = records.create_system_run(
            task, workflow_step=run.workflow_step, outcome="success", detail=change.line
        )
        records.emit_event(recorded, change.event_type, {**change.payload, "reason": change.line})


def with_reason(reason: str | None, account: StartAccount) -> str | None:
    """``reason`` with what the checks found added to it (once)."""

    if account.reason is None:
        return reason
    if not reason:
        return account.reason
    return reason if account.reason in reason else f"{reason} {account.reason}"


__all__ = [
    "CUT_OFF_OUTCOME",
    "UNCHECKED_EVENT",
    "UNCHECKED_WORDS",
    "VIOLATION_EVENT",
    "StartAccount",
    "account_for_step_start",
    "record_account",
    "with_reason",
]
