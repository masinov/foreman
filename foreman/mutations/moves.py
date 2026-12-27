"""A person moving a task to a step of its workflow, and passing over a merge's check (ADR-0053 decision 2).

An **override** is a person moving a task where its step's outcome did not
lead, or past a check that refused. ``move_task_to_step`` sends a task with
no step running to a step of its own workflow, with a reason, and writes one
``override`` transition: the person, the reason, where the task's last
outcome had led and each check passed over (``domain/merge_checks.py``).

- A move to the merge step still meets the merge's checks: each check that
  refuses now must be passed over by its name, in the same command, or the
  move is refused. What the person passed over is recorded with the commit
  it was given at, and the merge step reads it there.
- A move that leaves out the merge (read from the workflow's graph,
  ``WorkflowDefinition.merges_left_out``: the merge lies between where the
  task is and where it is put, and none is on record) records the merge as
  passed over, whatever the target step is called. The task is not merged:
  a move to the step that ends the workflow (``_builtin:mark_done``) closes
  it by hand, as ``foreman task done`` does, and a task moved to a step after
  the merge runs on and ends saying it was not merged
  (``engine/builtins/done.py``).
- "No step is running" is checked twice: when the task is read, and in the
  transaction that writes the move, with the task's lease, as the engine's
  fenced writes check it (``LeaseStore.hold_task_for_change``). A task an
  engine took in between, or whose status, step, step start or last move
  changed, is refused, and nothing is written. What the checks of a cut-off
  step find (a stored step start) is read before the hold and written after
  it, in the same transaction.
- A merge waiver (``waive_merge``) is such an override: it passes over one
  check and leaves the task where it is.

Who may: the task's responsible person, or an owner of the project
(ADR-0050), signed in; never a script's token.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..definitions.task_workflow import task_workflow
from ..domain.actors import person_actor
from ..domain.errors import ForemanError
from ..domain.hand_merge import MERGE_ROLE
from ..domain.judged_criteria import criteria_digest
from ..domain.merge_checks import (
    CRITERIA_CHANGED,
    MERGE_CHECKS,
    MERGE_STEP,
    WAIVER_CHECKS,
    PassOver,
    PassOverError,
    known_check,
)
from ..domain.models import Project, Task
from ..domain.transitions import OVERRIDE, POLICY, STEP, Transition, move_task
from ..definitions.workflows import WorkflowDefinition
from ..history.blocks import block_of
from ..repo.git import head_sha
from ..store.leases import TaskAsRead
from . import authority
from .base import MutationBase, MutationError

#: The role of the step that ends a workflow.
MARK_DONE_ROLE = "_builtin:mark_done"

#: What the merge's checks refuse now for a task: ``(check, reason)`` in the
#: guard's order. The engine's guard reads them (``engine/builtins/completion.py``,
#: ``merge_refusals``); a surface hands it in, since this layer is below the engine.
MergeRefusals = Callable[[Project, Task], list[tuple[str, str]]]


@dataclass(frozen=True)
class TaskMove:
    """A person's move as written: the task after it and the transition."""

    task: Task
    transition: Transition
    closed: bool = False


class MoveMutations(MutationBase):
    """A person's move of a task to a step, and a merge waiver: both overrides."""

    # ── who may ──────────────────────────────────────────────────────────

    def _require_responsible_or_owner(self, task: Task, *, to: str) -> None:
        """Refuse a person who is neither the task's responsible person nor an owner (ADR-0050).

        Read again: the task in hand may be older than a change of its
        responsible person. Nothing is checked when no person acts (the
        server's own change, ADR-0050 section 5).
        """

        current = self.store.get_task(task.id) or task
        own = self.person is not None and current.responsible_id == self.person.id
        if not own:
            self._require(task.project_id, authority.OWNER, to=to)

    def _person_who_moves(self) -> str:
        """Who an override names: the signed-in person, else who acts or the surface."""

        return person_actor(self.person.id) if self.person is not None else self._who()

    # ── where the last outcome led ───────────────────────────────────────

    def _led_to(self, task: Task) -> dict[str, Any]:
        """Where the task's last outcome had led: its step's or a setting's last move, and the task's status."""

        last = next(
            (
                move
                for move in reversed(self.store.transitions(task.id))
                if move.made_by in (STEP, POLICY)
            ),
            None,
        )
        return {
            "step": last.to_step if last is not None else task.workflow_current_step,
            "outcome": last.outcome if last is not None else None,
            "status": task.status,
        }

    def _branch_commits(self, project: Project, task: Task) -> tuple[str, str, str]:
        """The task branch's name, its head and the default branch's head, for a pass-over's record."""

        branch = task.branch_name or ""
        if not branch:
            raise MutationError(
                f"Task {task.task_key or task.id} has no branch: there is no commit to pass a check over at."
            )
        try:
            branch_sha = head_sha(project.repo_path, f"refs/heads/{branch}") or ""
            base_sha = head_sha(project.repo_path, f"refs/heads/{project.default_branch}") or ""
        except Exception as exc:  # noqa: BLE001 - any git failure refuses the pass-over
            raise MutationError(f"Failed to read the branch's commit: {exc}") from exc
        if not branch_sha:
            raise MutationError(f"Branch {branch!r} has no commit to pass a check over at.")
        return branch, branch_sha, base_sha

    # ── a move to a step ─────────────────────────────────────────────────

    def move_task_to_step(
        self,
        task: Task,
        to_step: str,
        *,
        reason: str,
        pass_over: Iterable[str] = (),
        merge_refusals: MergeRefusals | None = None,
    ) -> TaskMove:
        """Move ``task`` to ``to_step`` of its own workflow, on a person's word.

        ``pass_over`` names the merge's checks the person passes over, by
        their names (``domain/merge_checks.py``); only on a move to the merge
        step, and only checks that refuse. ``merge_refusals`` reads the
        checks that refuse now; a move to the merge step without it is
        refused, since the checks could not be read.
        """

        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise MutationError("Say why the task is moved: a reason is required.")
        self._require_signed_in_person()
        current = self.store.get_task(task.id) or task
        # What the move is made from, compared where it is written (``hold``).
        read = TaskAsRead(
            status=current.status,
            step=current.workflow_current_step,
            step_start_step=current.step_start_step,
            step_start_head=current.step_start_head,
            last_move=self.store.last_task_move(current.id),
        )
        self._require_responsible_or_owner(current, to="move a task that is not yours")
        names = self._check_names(pass_over)
        self._refuse_unmovable(current)
        project = self.store.get_project(current.project_id)
        if project is None:
            raise MutationError(f"Project not found: {current.project_id}")
        workflow = self._workflow_of(project, current)
        step = workflow.get_step((to_step or "").strip())
        if step is None:
            raise MutationError(
                f"Step {to_step!r} is not in the workflow of task {current.task_key or current.id} "
                f"({workflow.id}); its steps are: {', '.join(s.id for s in workflow.steps)}."
            )
        if names and step.role != MERGE_ROLE:
            raise MutationError(
                "A check of the merge is passed over only on a move to the merge step "
                f"({', '.join(s.id for s in workflow.steps_of_role(MERGE_ROLE)) or 'none in this workflow'})."
            )
        passed: list[Mapping[str, Any]] = []
        subject: str | None = None
        if step.role == MERGE_ROLE:
            passed, subject = self._meet_merge_checks(project, current, names, merge_refusals)
        closing = step.role == MARK_DONE_ROLE
        # Whether the move leaves out the merge is read from the graph,
        # whatever the target is called: a merge between where the task is
        # and where it is put, and not behind it (none on record).
        if self._recorded_merge_sha(current) is None:
            for merge in workflow.merges_left_out(current.workflow_current_step, step.id):
                passed.append(PassOver(check=MERGE_STEP, step=merge.id).as_dict())
        led_to = self._led_to(current)

        def hold() -> None:
            # "No step is running" is checked where the move is written: the
            # task's lease, taken in the write's own transaction as an engine
            # takes it, and the task as it was read: its status, its step, its
            # step start and its last move (``hold_task_for_change``).
            self._hold_for_change(
                current,
                read,
                "move",
                nothing="nothing was moved",
                holder=self._person_who_moves(),
                ignore_left_runs=False,
            )

        def mover(moved: Task, target: str | None) -> None:
            move_task(
                moved,
                target,
                made_by=OVERRIDE,
                outcome="move",
                actor=self._person_who_moves(),
                reason=clean_reason,
                subject=subject or self._subject(moved),
                led_to=led_to,
                passed_over=tuple(passed) or None,
            )

        if closing:
            # Closed by hand, as ``foreman task done`` closes a task: its
            # checks of a step cut off, its event, no merge.
            closed = self.complete_task(current, clean_reason, mover=mover, hold=hold)
            return TaskMove(task=closed, transition=self._last_move(closed), closed=True)
        # What a cut-off step did is checked here, in memory, and written
        # with the move, after the hold: a move the hold refuses has written
        # nothing, and a block made since is not written over.
        settlement = self._settle_step_start(current)
        if settlement.refusal is not None:
            with self._one_transaction():
                hold()
                refused = self._write_settlement(current, settlement, "moved")
            assert refused is not None
            raise refused
        unchecked = dict(settlement.unchecked)
        from_status, from_step = current.status, current.workflow_current_step
        current.status = "todo"
        current.blocked_reason = None
        current.block = None
        current.completed_at = None
        current.workflow_carried_output = None
        # A person's decision starts the counts and the models over (ADR-0041),
        # as an unblock does.
        current.step_visit_counts = {}
        current.step_failures = {}
        mover(current, step.id)
        with self._one_transaction():
            hold()
            self._write_settlement(current, settlement, "moved")
            self._write_change(current)
            self.store.clear_task_hold(current.id)
            self._audit(
                current,
                "human.task_moved",
                step="move",
                from_status=from_status,
                from_step=from_step,
                to_step=step.id,
                reason=clean_reason,
                passed_over=[dict(entry) for entry in passed],
                **unchecked,
            )
        moved = self.store.get_task(current.id) or current
        return TaskMove(task=moved, transition=self._last_move(moved))

    def _check_names(self, pass_over: Iterable[str]) -> list[str]:
        names: list[str] = []
        for name in pass_over:
            try:
                check = known_check(name)
            except PassOverError as exc:
                raise MutationError(str(exc)) from exc
            if check not in names:
                names.append(check)
        return names

    def _refuse_unmovable(self, task: Task) -> None:
        """Refuse a task that is finished, not yet in a sprint, running, or waiting for an answer."""

        label = task.task_key or task.id
        if task.status not in ("todo", "in_progress", "blocked"):
            raise MutationError(
                f"Task {label} is {task.status}; only a queued, unfinished or blocked task is moved."
            )
        if self._in_backlog(task):
            raise MutationError(f"Task {label} is in the backlog; plan it into a sprint first.")
        if task.id in self.store.task_ids_in_use(task.project_id):
            raise MutationError(
                f"Task {label} has a step running. Stop it first "
                f"(`foreman pause {task.project_id} --task {label} --now`, or Stop in the "
                "dashboard), then move it."
            )
        if task.status == "blocked":
            block = block_of(self.store, task)
            if block is not None and block.kind == "question":
                raise MutationError(
                    f"Task {label} waits for an answer to a question; answer it "
                    "(`foreman task answer`) instead."
                )

    def _workflow_of(self, project: Project, task: Task) -> WorkflowDefinition:
        """The task's own workflow: the one it started with (ADR-0053 decision 1)."""

        try:
            workflow = task_workflow(self.store, task, project=project)
        except ForemanError as exc:
            raise MutationError(str(exc)) from exc
        if workflow is None:
            raise MutationError(
                f"Task {task.task_key or task.id} has no workflow: project {project.id!r} "
                "names one it does not define."
            )
        return workflow

    def _meet_merge_checks(
        self,
        project: Project,
        task: Task,
        names: list[str],
        merge_refusals: MergeRefusals | None,
    ) -> tuple[list[Mapping[str, Any]], str | None]:
        """The pass-overs a move to the merge step records; refused while a check refuses unnamed."""

        if merge_refusals is None:
            raise MutationError("The merge's checks could not be read here; the move is refused.")
        try:
            refused = merge_refusals(project, task)
        except ForemanError as exc:
            raise MutationError(f"The merge's checks could not be read: {exc}") from exc
        refusing = [name for name, _ in refused]
        unnamed = [(name, why) for name, why in refused if name not in names]
        if unnamed:
            lines = "; ".join(f"{name}: {why}" for name, why in unnamed)
            raise MutationError(
                f"The merge's checks refuse it: {lines} Pass a check over by its name "
                f"(--pass-over {unnamed[0][0]}), with your reason, or move the task elsewhere."
            )
        idle = [name for name in names if name not in refusing]
        if idle:
            raise MutationError(
                f"{', '.join(idle)} does not refuse this merge: nothing to pass over."
            )
        if not names:
            return [], None
        branch, commit, base = self._branch_commits(project, task)
        return (
            [
                PassOver(
                    check=name,
                    branch=branch,
                    commit=commit,
                    base=base or None,
                    criteria=criteria_digest(task.acceptance_criteria) if name == CRITERIA_CHANGED else None,
                ).as_dict()
                for name in names
            ],
            commit,
        )

    def _last_move(self, task: Task) -> Transition:
        return self.store.transitions(task.id)[-1]

    # ── a merge waiver ───────────────────────────────────────────────────

    def waive_merge(
        self,
        task: Task,
        *,
        waiver_type: str,
        reason: str,
        approved_by: str | None = None,
    ) -> Transition:
        """Let a task merge past one check, at its branch's current commit: an override (ADR-0053).

        The waiver is a move of the task to where it is, made by the person,
        passing over the check: it names the branch and the commits it was
        given at, so a later commit is not covered by it. The task's row is
        not written, and it stays where it is: a blocked task is unblocked
        after, as before.

        Who may: the task's responsible person or an owner, signed in
        (ADR-0050, ADR-0053 decision 2); a script's token is refused.
        ``approved_by`` names who approved when no person is signed in.
        """

        self._require_signed_in_person()
        if waiver_type not in WAIVER_CHECKS:
            raise MutationError(
                f"Invalid waiver type {waiver_type!r}. "
                f"Must be one of: {', '.join(sorted(WAIVER_CHECKS))}"
            )
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise MutationError("Say why the check is passed over: a reason is required.")
        current = self.store.get_task(task.id) or task
        self._require_responsible_or_owner(current, to="let a task merge past a check")
        project = self.store.get_project(current.project_id)
        if project is None:
            raise MutationError(f"Project not found: {current.project_id}")
        # The branch of the task in hand, as the waiver command names it.
        branch, commit, base = self._branch_commits(project, task)
        actor = (
            self._person_who_moves()
            if self.person is not None
            else ((approved_by or "").strip() or self._who())
        )
        move = move_task(
            current,
            current.workflow_current_step,
            made_by=OVERRIDE,
            outcome="waive",
            actor=actor,
            reason=clean_reason,
            subject=commit or self._subject(current),
            led_to=self._led_to(current),
            passed_over=(
                PassOver(check=waiver_type, branch=branch, commit=commit, base=base or None).as_dict(),
            ),
        )
        assert move is not None  # a person's move is always recorded
        self.store.write_moves_alone([move])
        current.pending_moves.clear()
        return move

    def revoke_waiver(self, transition_id: str) -> Transition:
        """Withdraw what an override passed over (a waiver, or a move's pass-overs).

        The move stays in the ledger as it was; a row of its own says it no
        longer holds. The same people may as may give one.
        """

        self._require_signed_in_person()
        move = self.store.get_transition(transition_id)
        if move is None or move.made_by != OVERRIDE or not move.passed_over or move.owner_kind != "task":
            raise MutationError(f"Waiver not found: {transition_id}")
        task = self.store.get_task(move.owner_id)
        if task is not None:
            self._require_responsible_or_owner(task, to="revoke a waiver")
        else:
            self._require(move.project_id, authority.OWNER, to="revoke a waiver")
        if not self.store.revoke_override(
            move, revoked_by=self._person_who_moves(), revoked_at=self._now().isoformat()
        ):
            raise MutationError(f"Waiver already revoked: {transition_id}")
        return move


__all__ = ["MERGE_CHECKS", "MoveMutations", "TaskMove", "MergeRefusals"]
