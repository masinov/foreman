"""A person's changes to one task: accept, block and unblock, cancel, mark
done and reopen, delete, edit, and guidance for its next step.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..definitions.gate_steps import step_cap
from ..history.blocks import block_of
from ..domain.blocks import BLOCK_SCOPES, Block
from ..domain.rests_on import RestsOnError, parse_entry
from ..domain.models import (
    TASK_TYPES,
    Event,
    Sprint,
    Task,
    validate_executor_overrides,
)
from ..domain.frozen import FROZEN_ACCEPTED_EVENT
from ..repo import rests_on as rests_on_repo
from ..repo.frozen import accept_frozen as accept_frozen_files, judge_touched
from ..history.step_start import StartAccount, account_for_step_start, with_reason
from ..definitions.layers import project_definitions
from ..definitions.task_workflow import task_workflow
from ..history.records import RunRecords
from ..notifications.delivery import NotificationDispatcher
from ..domain.transitions import NO_COMMIT, OVERRIDE, STEP, move_task
from ..history.routes import RouteChoice, record_route_taken, resolve_route, route_record
from ..repo.git import GitError
from .backlog import PLANNABLE_SPRINT_STATUSES
from ..history.capped import PastCap, past_cap, settled_words
from .base import (
    _RESOLVED_TASK_STATUSES,
    THE_FILER,
    MutationBase,
    MutationError,
    _join_warnings,
    slug_id,
)
from . import authority

#: Task fields a person may edit, and the statuses whose edits an agent must
#: hear about (they are recorded as ``human.task_edited``).
TASK_EDIT_FIELDS: tuple[str, ...] = (
    "title",
    "task_type",
    "acceptance_criteria",
    "rests_on",
    "labels",
    "description",
    "priority",
    "depends_on_task_ids",
    "executor_overrides",
    # The workflow the task names (ADR-0053 decision 1); None names none.
    # Only before its first step starts: then its workflow is chosen.
    "workflow",
)

#: The task's attribute for an edited field, where its name is another.
_EDIT_ATTRIBUTES = {"workflow": "named_workflow"}


#: Statuses in which what a task waits for can still change: once it has
#: started, the engine no longer looks at its dependencies.
_DEPENDENCY_EDIT_STATUSES = frozenset({"triage", "todo"})


_EDIT_AUDITED_STATUSES = frozenset({"in_progress", "blocked"})


@dataclass(frozen=True)
class TaskRemoval:
    """What cancelling or deleting a task did to its worktree."""

    task: Task
    removed_worktree: str | None = None
    warning: str | None = None
    changed: bool = True


@dataclass(frozen=True)
class StartSettlement:
    """What the checks of a cut-off step's range found, read and not yet written (``_settle_step_start``).

    ``account`` is what the checks returned, written as
    :meth:`TaskMutations._record_step_start` writes it; ``unchecked`` is what a
    person's event records when a range that could not be checked is accepted
    (``accepted_unchecked``); ``refusal`` is what the checks found when it
    blocks the task instead of the change asked for.
    """

    step: str | None = None
    account: StartAccount | None = None
    unchecked: Mapping[str, object] = dataclasses.field(default_factory=dict)
    refusal: StartAccount | None = None


class TaskMutations(MutationBase):
    """Changes to one task, checked and audited."""

    def accept_task(self, task: Task) -> Task:
        """Accept filed work: ``triage`` becomes ``todo``.

        A backlog task stays in the backlog, accepted and not planned; a task
        filed straight into a sprint joins that sprint's queue. Read, checked
        and written under a hold: one declined meanwhile stays declined.
        """

        with self._one_transaction():
            read = self._read_for_change(task)
            if task.status != "triage":
                raise MutationError(
                    f"Cannot accept a task with status '{task.status}'; only tasks in "
                    "triage can be accepted."
                )
            self._hold_for_change(task, read, "accept")
            task.status = "todo"
            self.store.save_task(task)
            self._audit(task, "human.task_accepted", step="triage", from_status="triage")
        return task

    def block_task(self, task: Task, reason: str) -> Task:
        """Hold a task, with a reason, until someone unblocks it (ADR-0043).

        A task whose step is running is blocked when the step ends: the
        engine owns the task's status until then, so the Block waits on the
        task (``block_requested``) and holds it meanwhile. Unblock starts
        the task's workflow over, as it always has. Both are written under
        a hold: a task that changed since it was read is refused.
        """

        read = self._read_for_change(task)
        if self._in_backlog(task):
            raise MutationError(
                f"Task {task.id} is in the backlog, where nothing runs; there is nothing "
                "to block. Decline it, or plan it into a sprint first."
            )
        if task.status not in ("todo", "in_progress"):
            raise MutationError(
                f"Task {task.id} cannot be blocked from status {task.status}; only a task "
                "that is queued or under way can be."
            )
        if task.block_requested:
            raise MutationError(f"Task {task.id} is already being blocked.")
        running = self.store.list_runs(task_id=task.id, status="running")
        if any(run.role_id in ("_builtin:merge", "_builtin:mark_done") for run in running):
            # Blocked after its merge, it would start over from the first
            # step on a branch that is already merged.
            raise MutationError(
                f"Task {task.id} is being merged; block it once the merge has ended, "
                "or reopen it later."
            )
        engine_on_it = (
            bool(running)
            or self.store.get_active_lease(
                project_id=task.project_id, resource_type="task", resource_id=task.id
            )
            is not None
            or self.store.worker_running_task(task.id) is not None
        )
        if task.status == "in_progress" and engine_on_it:
            # The engine owns the task's status while it works on it, and its
            # next write would undo a block made now: the Block waits on the
            # task, holds it, and is applied when the engine lets it go.
            with self._one_transaction():
                fresh = self.store.get_task(task.id)
                if fresh is None or fresh.status != "in_progress":
                    # The step ended the task meanwhile: a Block left waiting
                    # on it would be applied to finished work.
                    now = fresh.status if fresh is not None else "gone"
                    raise MutationError(
                        f"Task {task.id} is {now} now, not in_progress as it was read; "
                        "nothing was changed."
                    )
                self.store.request_task_block(
                    task.id, reason=reason, block=Block(kind="person"), by=self._who()
                )
                fresh = self.store.get_task(task.id) or task
                self._audit(
                    fresh,
                    "human.task_blocked",
                    step="block",
                    from_status=task.status,
                    reason=reason,
                    after_step=task.workflow_current_step,
                )
            return fresh
        from_status = task.status
        task.status = "blocked"
        task.blocked_reason = reason
        task.block = Block(kind="person", step=task.workflow_current_step)
        task.completed_at = None
        # Unblock starts the workflow over; a resume step left here could
        # read as a gate waiting for a decision.
        self._move_by_person(task, None, action="block", reason=reason)
        task.workflow_carried_output = None
        # What a cut-off step did is checked before its start goes; what the
        # check finds is added to the person's reason, and to its record.
        # It is read here and written after the hold.
        start_step = task.step_start_step
        found = self._check_step_start(task)
        if found is not None and found.reason is not None:
            task.blocked_reason = reason = f"{reason} {found.reason}"
            task.block = found.on(task.block)
        with self._one_transaction():
            self._hold_for_change(task, read, "block")
            self._record_step_start(task, start_step, found)
            self._write_change(task)
            self.store.clear_task_hold(task.id)
            self._audit(
                task, "human.task_blocked", step="block", from_status=from_status, reason=reason
            )
        return self.store.get_task(task.id) or task

    def _account_step_start_full(self, task: Task) -> StartAccount | None:
        """Run the checks of a cut-off step's range before its start is dropped, and record them.

        See :meth:`_check_step_start`; the result is stored at once.
        """

        step = task.step_start_step
        account = self._check_step_start(task)
        self._record_step_start(task, step, account)
        # A clean range (only freezes made) is no finding.
        return account if account is not None and account.reason is not None else None

    def _check_step_start(self, task: Task) -> StartAccount | None:
        """Run the checks of a cut-off step's range, changing nothing but ``task`` in memory.

        A stored step start is never dropped unchecked (ADR-0041 section 5):
        the write-scope check and the freeze accounting run on the range and
        what they find is returned. ``None`` when the task has no start or the
        range is clean. ``task`` is changed in place (the start is gone unless
        a check could not run); :meth:`_record_step_start` stores it.
        """

        if task.step_start_step is None:
            return None
        project = self.store.get_project(task.project_id)
        return account_for_step_start(self.store, project, task)

    def _record_step_start(self, task: Task, step: str | None, account: StartAccount | None) -> None:
        """Store what :meth:`_check_step_start` changed on ``task``, and record what it found."""

        if account is None or step is None:
            return
        self.store.write_step_start(task)
        if account.reason is not None:
            for event_type, payload in account.events:
                self._audit(task, event_type, step=step, extra={**payload, "detail": account.reason})
        for change in account.recorded:
            self._audit(
                task, change.event_type, step=step, extra={**change.payload, "reason": change.line}
            )

    def _settle_step_start(self, task: Task) -> StartSettlement:
        """Run the checks of a cut-off step's range and decide, writing nothing.

        ``task`` is changed in memory only (its start dropped, its frozen
        files): a change made under a hold (:meth:`_hold_for_change`) writes it, with
        :meth:`_write_settlement`, in the transaction that writes the change,
        after the hold, so that nothing of it is written when the hold
        refuses. A range that could not be checked is accepted on the
        person's word; anything else the checks find refuses the change.
        """

        step = task.step_start_step
        account = self._check_step_start(task)
        found = account if account is not None and account.reason is not None else None
        if found is not None and found.unchecked:
            task.clear_step_start()
            return StartSettlement(
                step=step,
                account=account,
                unchecked={"accepted_unchecked": {"step": step, "detail": found.reason}},
            )
        return StartSettlement(step=step, account=account, refusal=found)

    def _write_settlement(self, task: Task, settlement: StartSettlement, verb: str) -> MutationError | None:
        """Write what :meth:`_settle_step_start` decided; inside the change's own transaction.

        Returns the refusal to raise once the transaction has committed (the
        task is then blocked with what the checks found), or ``None`` when the
        change goes on.
        """

        self._record_step_start(task, settlement.step, settlement.account)
        if settlement.refusal is None:
            return None
        return self._block_for_start(task, settlement.refusal, settlement.step, verb)

    def _block_for_start(
        self, task: Task, account: StartAccount, step: str | None, verb: str
    ) -> MutationError:
        """Block the task with what the check of its cut-off step found; the refusal of ``verb`` to raise.

        A task blocked already keeps its block, with what the checks found
        added to it: the block as it is stored now, after the hold, since
        another person may have changed its scope since ``task`` was read.
        """

        reason = account.reason or ""
        self._take_stored(task)
        block = block_of(self.store, task) or Block(kind="step_start", step=step)
        task.status = "blocked"
        task.blocked_reason = with_reason(task.blocked_reason, StartAccount(reason=reason))
        task.block = account.on(block)
        task.completed_at = None
        # The checks of the step that was cut off block it, not the person.
        move_task(task, None, made_by=STEP, outcome="blocked", reason=reason, subject=self._subject(task))
        task.workflow_carried_output = None
        self._write_change(task)
        self.store.clear_task_hold(task.id)
        return MutationError(f"Task {task.id} was blocked, not {verb}: {reason}")

    def settle_requested_block(self, task: Task) -> None:
        """Check a cut-off step's range before a Block that waited for it is applied.

        The reason of the waiting Block gets what the checks found added to it.
        """

        fresh = self.store.get_task(task.id)
        if fresh is None or not fresh.block_requested or fresh.step_start_step is None:
            # No start to check: nothing changes, and nothing is written.
            return
        account = self._account_step_start_full(fresh)
        if fresh.step_start_step is None:
            # Also where there was nothing to check it by, and so no account.
            self.store.write_step_start(fresh)
        if account is not None:
            self.store.request_task_block(
                fresh.id,
                reason=with_reason(fresh.block_requested, StartAccount(reason=account.reason))
                or str(account.reason),
                block=account.on(fresh.requested_block or Block(kind="person")),
            )

    def set_block_scope(self, task: Task, scope: str) -> Task:
        """Widen a blocked task's block to the project, or narrow it to the task (ADR-0053 decision 6).

        A block of the project's scope holds the project's queue: nothing new
        starts until it ends. A block of the task's scope holds the task, the
        tasks that depend on it and those that conflict with it. Who changed
        it and when is written on the block's record and in an event.
        """

        if scope not in BLOCK_SCOPES:
            raise MutationError(f"Unknown block scope {scope!r}; one of: {', '.join(BLOCK_SCOPES)}.")
        if task.status != "blocked":
            raise MutationError(f"Task {task.id} is not blocked; only a block has a scope.")
        block = block_of(self.store, task) or Block(kind="unrecorded")
        if block.scope == scope:
            raise MutationError(f"Task {task.id}'s block already has the {scope}'s scope.")
        by = self.actor or self.via
        at = self._now().isoformat().replace("+00:00", "Z")
        changed = block.with_scope(scope, by=by, at=at)
        if not self.store.set_task_block_scope(task.id, block, changed):
            raise MutationError(
                f"Task {task.id}'s block changed meanwhile (it ended, or its scope was "
                "changed); read it again."
            )
        fresh = self.store.get_task(task.id) or task
        self._audit(
            fresh,
            "human.block_scope_changed",
            step="block_scope",
            from_status=task.status,
            kind=block.kind,
            from_scope=block.scope,
            scope=scope,
        )
        return fresh

    def unblock_task(
        self, task: Task, *, reset_visits: bool = False, reason: str | None = None
    ) -> Task:
        """Return a blocked task to the queue, starting its workflow over.

        A task blocked by a step's own cap (``max_visits``) resumes at that
        step and its visit counts are kept, except that the capped step's
        count drops by one so the step runs once more; the next entry
        blocks again. ``reset_visits`` is a person saying the counts start
        over: all of them reset, and the task resumes at the step.

        A step that ended for a reason that was not its work (a lost worker,
        tests that could not be run, a merge its trees refused: a block of
        kind ``step_lost``) resumes at that step, as one the time limit
        stopped does; no earlier step is repeated (FOR-F3).

        Unblocking a write-scope block (a step committed, or left uncommitted,
        paths outside its role's scope) accepts those commits and files: the
        event records them in ``accepted_write_scope`` and the workflow starts
        over as for any other block.

        What the block is, and what carrying on needs, is the block's record
        (``domain/blocks.py``): never the reason's words or the task's events.

        A Block still waiting for the task's step to end is withdrawn
        instead, and the task carries on where it is: that takes no hold,
        since the engine has the task. Everything else is written under one:
        a task that changed since it was read is refused, and is left as it is.
        Where the task stays blocked, only what was found is added, to the
        block as it is stored under the hold: a scope another person set
        meanwhile (:meth:`set_block_scope`) is kept.
        """

        if task.block_requested and task.status != "blocked":
            with self._one_transaction():
                if self.store.withdraw_task_block_request(task.id):
                    fresh = self.store.get_task(task.id) or task
                    self._audit(
                        fresh,
                        "human.task_unblocked",
                        step="unblock",
                        from_status=task.status,
                        reason=task.block_requested,
                    )
                    return fresh
        read = self._read_for_change(task)
        if task.status != "blocked":
            raise MutationError(f"Task {task.id} is not blocked.")
        project = self.store.get_project(task.project_id)
        # What the block is and what carrying on needs: its record, never
        # its reason's words or its events (``domain/blocks.py``).
        block = block_of(self.store, task) or Block(kind="unrecorded")
        if block.kind == "gate":
            raise MutationError(
                f"Task {task.id} is paused at a workflow gate; use `foreman approve` "
                "or `foreman deny` instead."
            )
        if block.kind == "question":
            raise MutationError(
                f"Task {task.id} waits for an answer to a question; use "
                "`foreman task answer` instead."
            )
        why = reason
        reason = task.blocked_reason
        # Where the task goes on from: kept unless a branch below says.
        target = task.workflow_current_step
        resumed_after: str | None = None
        accepted_past: tuple[str, ...] = ()
        past_choice: RouteChoice | None = None
        # A cap blocks only while its step still has one (the workflow may
        # have changed since): otherwise the workflow starts over.
        capped = block.step if block.kind == "step_cap" and self._still_capped(task, block.step) else None
        unreadable = block.route if block.kind == "route_unreadable" and block.step else None
        # A limit or models-exhausted block kept its resume point: carry on from it.
        keeps_resume_point = block.kind in ("project_limit", "models_exhausted")
        timed_out = block.resume_at if block.kind in ("step_timed_out", "step_lost") else None
        accepted = block.write_scope
        # Every decision that git can fail is made first, on the task in
        # memory: an error leaves the task, its step start and its records as
        # they are stored, and only the reason says what could not be read.
        # What the person accepted is used up only by the change made after.

        def hold() -> None:
            # First in each transaction that writes the task below.
            self._hold_for_change(task, read, "unblock")
            # A Block that waited while the engine itself blocked the task is moot.
            self.store.withdraw_task_block_request(task.id)

        def stays_blocked(why: str) -> Task:
            with self._one_transaction():
                hold()
                self._take_stored(task)
                task.blocked_reason = with_reason(task.blocked_reason, StartAccount(reason=why))
                self._write_change(task)
            return self.store.get_task(task.id) or task

        start_step = task.step_start_step
        account = self._check_step_start(task)
        unchecked: dict[str, object] = {}
        if account is not None and account.unchecked and block.range_unchecked:
            # The check could not run before, and could not now: this unblock
            # accepts the range unchecked, as the reason said it would.
            task.clear_step_start()
            unchecked = {"accepted_unchecked": {"step": start_step, "detail": account.reason}}
        elif account is not None and account.reason is not None:
            # The checks found something (or could not run): the task stays
            # blocked, with that added to its reason, and it is recorded;
            # unblocking again accepts it.
            with self._one_transaction():
                hold()
                self._record_step_start(task, start_step, account)
                self._take_stored(task)
                task.blocked_reason = with_reason(task.blocked_reason, StartAccount(reason=account.reason))
                task.block = account.on(block_of(self.store, task) or block)
                self._write_change(task)
            return self.store.get_task(task.id) or task
        past: PastCap | None = None
        if capped is not None and unreadable is None and not reset_visits:
            past = self._past_cap(project, task, capped)
            if past.blocked is not None:
                return stays_blocked(past.blocked)
        route_choice: RouteChoice | None = None
        if unreadable is not None:
            resumed, route_choice, routed_to = self._resume_at_route(project, task, block)
            if resumed is not None:
                return stays_blocked(resumed)
            target = routed_to
        task.status = "todo"
        task.blocked_reason = None
        task.block = None
        if unreadable is not None:
            # The step finished: resume at the step its route chose, counts kept.
            task.step_failures = {}
        elif timed_out is not None:
            # The time limit stopped a step that changed nothing: it runs
            # again with what it was given, counts kept, and no earlier step
            # is repeated (FOR-134).
            target = timed_out
            if reset_visits:
                task.step_visit_counts = {}
        elif capped is not None:
            # Resume at the capped step; its count is kept (see above).
            target = capped
            if reset_visits:
                task.step_visit_counts = {}
            elif past is not None and past.to_step is not None:
                # Every frozen file touched at the cap was accepted by a person
                # after the block, nothing is touched now, and a planner had
                # applied its plan: the acceptance is the step's decision, so
                # the task goes on as after it, and its count stays at the cap
                # (history/capped.py).
                resumed_after = capped
                accepted_past = past.accepted
                past_choice = past.choice
                target = past.to_step
                task.workflow_carried_output = settled_words(past.accepted)
            else:
                # The step runs once more, with the text it was carrying.
                cap = step_cap(self.store, task, capped) or 1
                task.step_visit_counts[capped] = cap - 1
        else:
            if keeps_resume_point:
                target = block.resume_at
            else:
                target = None
                task.workflow_carried_output = None
            # A limit or models-exhausted block keeps the step it was about to
            # run and the text it carried; a person's decision starts the
            # counts over either way.
            task.step_visit_counts = {}
        # A person's decision starts the models over (ADR-0041).
        task.step_failures = {}
        task.completed_at = None
        # The person's move: where the task goes on from (no step: the
        # workflow starts over), with the route a condition chose, if any.
        chosen = route_choice if unreadable is not None else past_choice
        move_task(
            task,
            target,
            made_by=OVERRIDE,
            outcome="unblock",
            actor=self._who(),
            reason=(why or "").strip() or "unblock",
            subject=self._subject(task),
            route=route_record(chosen),
        )
        # Nothing below reads git: the change and its records are one transaction.
        with self._one_transaction():
            hold()
            if start_step is not None:
                # What the checks found clean (or the freezes they made) and the
                # start an unchecked range dropped.
                self._record_step_start(task, start_step, account)
            self._write_change(task)
            extra: dict[str, object] = dict(unchecked)
            if resumed_after is not None:
                extra["resumed_after"] = {
                    "step": resumed_after,
                    "to_step": task.workflow_current_step,
                    "accepted": list(accepted_past),
                }
                if past_choice is not None:
                    # The route chosen now is a line in the Activity, as when the
                    # engine chooses it after the step.
                    record_route_taken(
                        RunRecords(self.store, NotificationDispatcher(self.store)),
                        task,
                        resumed_after,
                        past_choice,
                    )
            if accepted is not None:
                extra["accepted_write_scope"] = {
                    key: accepted.get(key)
                    for key in ("step", "role", "kind", "from_sha", "to_sha", "paths", "path_count")
                }
            if route_choice is not None and unreadable is not None:
                # The route chosen now is a line in the Activity, as when the
                # engine chooses it after the step (sprint 70 final review).
                record_route_taken(
                    RunRecords(self.store, NotificationDispatcher(self.store)),
                    task,
                    str(block.step),
                    route_choice,
                )
            self._audit(
                task,
                "human.task_unblocked",
                step="unblock",
                from_status="blocked",
                reason=reason,
                **extra,
            )
        return task

    def _still_capped(self, task: Task, step: str | None) -> bool:
        """Whether ``step`` still has a cap in the task's workflow (one that will not load has none)."""

        if not step:
            return False
        try:
            return step_cap(self.store, task, step) is not None
        except Exception:  # noqa: BLE001 - a broken definition must not break unblocking
            return False

    def _past_cap(self, project: Any, task: Task, capped: str) -> PastCap:
        """What Unblock does at a step whose own cap blocks the task (``history/capped.py``)."""

        definitions = project_definitions(self.store, project.id)
        workflow = task_workflow(
            self.store, task, roles=definitions.roles, workflows=definitions.workflows, project=project
        )
        if workflow is None:
            return PastCap()
        return past_cap(
            self.store, project, workflow, definitions.roles, task, capped, judge=judge_touched
        )

    def _resume_at_route(
        self, project: Any, task: Task, block: Block
    ) -> tuple[str | None, RouteChoice | None, str | None]:
        """Choose again the route git could not read, and the step the task resumes at.

        Returns ``(None, choice, step)`` with the step the route chose
        (``choice`` when facts chose it, to be recorded), or the reason it
        could not (git still fails, or the route ends the workflow or none
        holds): the task then stays blocked. The caller moves the task.
        """

        workflow = task_workflow(self.store, task, project=project)
        if workflow is None:
            return "The workflow is not defined any more.", None, None
        step = str(block.step)
        recorded = block.route or {}
        try:
            transition, choice = resolve_route(
                workflow, project, task, step, str(recorded.get("trigger")), store=self.store
            )
        except (GitError, ValueError) as exc:
            return f"The route after step {step!r} still could not be chosen: {exc}", None, None
        if transition is None or transition.to_step is None or workflow.get_step(transition.to_step) is None:
            return (
                f"No route from step {step!r} leads to another step; edit the task or its workflow.",
                None,
                None,
            )
        carried = recorded.get("carried_output")
        task.workflow_carried_output = str(carried) if transition.carry_output and carried else None
        return None, choice, transition.to_step

    def accept_frozen(
        self,
        task: Task,
        *,
        expected_head: str,
        paths: Sequence[str] | None = None,
    ) -> Task:
        """A person accepts a change to frozen files: what the branch head holds is frozen now.

        The touched files (all of them, or the ``paths`` given) are frozen at
        the content the branch head holds, so ``frozen_touched`` no longer
        holds for them and the merge no longer refuses them. ``expected_head``
        is the head the person looked at: a branch that moved since is refused,
        so nobody accepts content they did not see. A change that is only in
        the worktree, not committed, is refused too. Only the frozen record is
        written, and only if it is as it was read, under the task's hold, so it
        cannot write over what the engine did meanwhile. Recorded with who and
        when, and listed in the Activity.
        """

        fresh = self.store.get_task(task.id) or task
        as_read = self._read_for_change(fresh)
        self._refuse_if_running(task, "accept the frozen change of")
        if not fresh.frozen:
            raise MutationError(f"Task {fresh.id} has no frozen files.")
        if not (expected_head or "").strip():
            raise MutationError(
                "Say which branch head you looked at (expected_head), so that what is accepted is what you saw."
            )
        project = self.store.get_project(fresh.project_id)
        if project is None:
            raise MutationError(f"Project not found: {fresh.project_id}")
        read = self.store.frozen_record(fresh.id)
        try:
            accepted = accept_frozen_files(
                project.repo_path,
                fresh,
                default_branch=project.default_branch,
                paths=list(paths) if paths else None,
                expected_head=expected_head,
            )
        except (ValueError, GitError) as exc:
            raise MutationError(str(exc)) from exc
        if not accepted:
            raise MutationError(f"Task {fresh.id} has no touched frozen files to accept.")
        now = self._now().isoformat()
        line = (
            f"Accepted the change to {len(accepted)} frozen file{'s' if len(accepted) != 1 else ''}: "
            + ", ".join(accepted)
        )
        with self._one_transaction():
            self._hold_for_change(fresh, as_read, "accept the frozen change of")
            if not self.store.replace_frozen(fresh.id, expected=read, frozen=fresh.frozen):
                raise MutationError(
                    f"Task {fresh.id} changed while the change was being accepted: look at it again, then accept."
                )
            self._audit(
                fresh,
                FROZEN_ACCEPTED_EVENT,
                step="accept_frozen",
                files=accepted,
                count=len(accepted),
                commit=fresh.frozen.commit,
                accepted_at=now,
                still_touched=[touch.path for touch in fresh.frozen.touched],
                reason=line,
            )
        return fresh

    def cancel_task(self, task: Task) -> TaskRemoval:
        """Cancel a task and remove its worktree. Cancelling twice changes nothing.

        Written under a hold: a task an engine took, or another person
        changed, since it was read is refused, and its worktree is left alone.
        """

        read = self._read_for_change(task)
        if task.status == "done":
            raise MutationError(f"Task {task.id} is already done and cannot be cancelled.")
        if task.status == "cancelled":
            return TaskRemoval(task=task, changed=False)
        self._refuse_if_running(task, "cancel")
        # A cancelled task merges nothing: what the checks find is recorded
        # (by the accounting's own events), never a reason to refuse.
        settlement = self._settle_step_start(task)
        from_status = task.status
        task.status = "cancelled"
        task.blocked_reason = None
        self._move_by_person(task, None, action="cancel")
        task.workflow_carried_output = None
        task.completed_at = self._now().isoformat()
        with self._one_transaction():
            self._hold_for_change(task, read, "cancel")
            self._record_step_start(task, settlement.step, settlement.account)
            self._write_change(task)
            self.store.clear_task_hold(task.id)
            self._audit(
                task,
                "human.task_cancelled",
                step="cancel",
                from_status=from_status,
                **settlement.unchecked,
            )
        # Only once the task is cancelled: a cancel the hold refuses must not
        # take the worktree from the engine that has the task.
        removed, warning = self._discard_worktree(task)
        if removed:
            self.store.clear_task_worktree(task.id, removed)
        frozen_warning = self._forget_frozen(task)
        return TaskRemoval(
            task=task,
            removed_worktree=removed,
            warning=_join_warnings(warning, frozen_warning),
        )

    def complete_task(
        self,
        task: Task,
        reason: str,
        *,
        merged: str | None = None,
        mover: Callable[[Task, str | None], None] | None = None,
        hold: Callable[[], None] | None = None,
    ) -> Task:
        """Mark a task done on a person's word, without running its workflow.

        For work that was finished outside the engine (merged by hand, done
        elsewhere, or no longer needed as a step-by-step run). The reason is
        recorded: the event is the only trace that Foreman did not verify
        this. The worktree is left alone, because it may hold work nobody
        has committed; `foreman worktree prune` removes it later.

        ``merged`` names the commit a person merged the task as: once the
        repository shows it is on the default branch and holds the task
        branch's head, the merge and the person's approval are recorded as
        the task's (``merges``), in the same transaction as the close. A task
        already marked done by hand gets only its merge recorded.

        An accepted task still in the backlog (work a person built and
        merged by hand, never planned) is closed only with ``merged``: the
        commit must be on the default branch, and must hold the task
        branch's head when the task has a branch. It stays in the backlog,
        done.

        ``mover`` writes the person's move instead of the close's own (a move
        to the step that ends the workflow, ``moves.py``, which records what
        it passed over). ``hold`` runs first in the transaction that writes
        the close, and refuses it by raising: the task's lease, and the task
        as it was read, checked where the close is written. A move gives its
        own (``moves.py``), from its own read of the task; any other close
        takes it here (``_hold_for_change``).
        What the checks of a cut-off step find is read before it and written
        after it, in that transaction: a close the hold refuses writes nothing.
        """

        if merged is not None and task.status == "done":
            self.record_merge_of_done_task(task, merged, reason)
            return self.store.get_task(task.id) or task
        if hold is None:
            read = self._read_for_change(task)

            def hold() -> None:
                self._hold_for_change(task, read, "mark done")

        in_backlog = self._in_backlog(task)
        if in_backlog and task.status == "triage":
            raise MutationError(
                f"Task {task.id} is filed and not accepted. Accept it first, or decline it."
            )
        if task.status not in ("todo", "in_progress", "blocked"):
            raise MutationError(
                f"Task {task.id} is {task.status}; only a queued, unfinished or "
                "blocked task can be marked done."
            )
        if in_backlog and merged is None:
            # Work in the backlog was never run by Foreman: only the commit
            # that carried it onto the default branch says it was done.
            raise MutationError(
                f"Task {task.id} is in the backlog. Name the commit that carried its work "
                "onto the default branch (foreman task done --merged <commit>) to close it, "
                "plan it into a sprint, or decline it."
            )
        self._refuse_if_running(task, "mark done")
        hand_merge = None
        if merged is not None:
            self._refuse_second_merge(task)
            project = self._hand_merge_project(task)
            hand_merge = (project, self._check_hand_merge(task, project, merged))
        # What a cut-off step did is checked here and written with the close,
        # after the hold: a close the hold refuses has written nothing.
        settlement = self._settle_step_start(task)
        if settlement.refusal is not None:
            with self._one_transaction():
                hold()
                refused = self._write_settlement(task, settlement, "marked done")
            assert refused is not None
            raise refused
        unchecked = dict(settlement.unchecked)
        from_status = task.status
        from_step = task.workflow_current_step
        task.status = "done"
        task.blocked_reason = None
        if mover is not None:
            mover(task, None)
        else:
            # A merge named by hand is recorded with the move: a task with
            # no branch is about the commit that carried its work.
            subject = self._subject(task)
            if subject == NO_COMMIT and hand_merge is not None:
                subject = hand_merge[1].sha
            self._move_by_person(task, None, action="complete", reason=reason, subject=subject)
        task.workflow_carried_output = None
        task.completed_at = self._now().isoformat()
        merge_event = None
        with self._one_transaction():
            hold()
            self._write_settlement(task, settlement, "marked done")
            if hand_merge is not None:
                merge_event = self._write_hand_merge(task, hand_merge[0], hand_merge[1], reason)
            self._write_change(task)
            self.store.clear_task_hold(task.id)
            self._end_notes_for_closed_task(task)  # type: ignore[attr-defined]
            self._audit(
                task,
                "human.task_completed",
                step="complete",
                from_status=from_status,
                from_step=from_step,
                reason=reason,
                merged=hand_merge[1].sha if hand_merge is not None else None,
                **({"from_backlog": True} if in_backlog else {}),
                **unchecked,
            )
        if merge_event is not None:
            self._announce(merge_event)
        self._forget_frozen(task)
        return task

    def reopen_task(self, task: Task) -> Task:
        """Return a done or cancelled task to the queue, workflow from the start.

        A task whose merge is recorded is not reopened (ADR-0053 decision 5):
        finished work is not rewritten. More work on what it merged is a new
        task that depends on it, and a defect in it is a finding against it
        (ADR-0045). A task closed by hand without a merge, and a cancelled
        task, are reopened: the branch is kept, and a cancelled task's
        worktree, removed when it was cancelled, is made again when it runs.
        Written under a hold, as a close is: a task that changed since it was
        read is refused.
        """

        read = self._read_for_change(task)
        if task.status not in _RESOLVED_TASK_STATUSES:
            raise MutationError(
                f"Task {task.id} is {task.status}; only a done or cancelled task "
                "can be reopened."
            )
        self._refuse_reopening_merged(task)
        sprint = self.store.get_sprint(task.sprint_id)
        if sprint is not None and not sprint.is_backlog and sprint.status not in PLANNABLE_SPRINT_STATUSES:
            raise MutationError(
                f"Sprint '{sprint.title}' is {sprint.status}, so nothing in it runs "
                "again. File a new task for the remaining work."
            )
        settlement = self._settle_step_start(task)
        if settlement.refusal is not None:
            with self._one_transaction():
                self._hold_for_change(task, read, "reopen")
                refused = self._write_settlement(task, settlement, "reopened")
            assert refused is not None
            raise refused
        from_status = task.status
        task.status = "todo"
        task.blocked_reason = None
        self._move_by_person(task, None, action="reopen")
        task.workflow_carried_output = None
        task.step_visit_counts = {}
        # A person's decision starts the models over (ADR-0041).
        task.step_failures = {}
        task.completed_at = None
        with self._one_transaction():
            self._hold_for_change(task, read, "reopen")
            self._write_settlement(task, settlement, "reopened")
            self._write_change(task)
            self.store.clear_task_hold(task.id)
            self._audit(
                task,
                "human.task_reopened",
                step="reopen",
                from_status=from_status,
                **settlement.unchecked,
            )
            # With the reopening: no engine takes it before it is paused.
            return self.join_sprint_pause(self.store.get_task(task.id) or task)

    def delete_task(self, task: Task) -> TaskRemoval:
        """Delete a task no step has started for, with its records, worktree and keep-refs.

        Only a task filed by mistake is deleted: once a step has started for
        it (its workflow instance, kept for good) or its merge is recorded
        (``task_merges``), it is refused, and the task is cancelled instead
        (ADR-0053 decision 5). Neither is read from events that retention
        prunes.
        The records written when a person files, accepts or plans a task are
        not a step. There is no audit event: the events of a deleted task are
        deleted with it.

        The task is read, checked and deleted in one transaction, under its
        hold: a step that starts meanwhile is either seen here or finds its
        task gone. The worktree and keep-refs go after it, so a refusal
        leaves them; a cleanup that fails does not undo the deletion and is
        reported on the returned ``TaskRemoval.warning``.
        """

        with self._one_transaction():
            read = self._read_for_change(task)
            self._refuse_deleting_what_ran(task)
            self._refuse_if_running(task, "delete")
            self._hold_for_change(task, read, "delete")
            waiting = self.store.tasks_waiting_for(task.id)
            self.store.delete_task(task.id)
        removed, warning = self._discard_worktree(task)
        frozen_warning = self._forget_frozen(task)
        released = None
        if waiting:
            names = ", ".join(each.task_key or each.id for each in waiting)
            released = (
                f"No longer waited for: {names} waited for this task and "
                f"{'does' if len(waiting) == 1 else 'do'} not now."
            )
        return TaskRemoval(
            task=task,
            removed_worktree=removed,
            warning=_join_warnings(warning, frozen_warning, released),
        )

    def _refuse_reopening_merged(self, task: Task) -> None:
        """Refuse to reopen a task whose merge is recorded, naming the two ways on."""

        sha = self._recorded_merge_sha(task)
        if sha is None:
            return
        name = task.task_key or task.id
        sha = sha[:10]
        raise MutationError(
            f"Task {name} is merged{f' (as {sha})' if sha else ''}, and a merged task is "
            "not reopened: what it did stays on record. For more work on what it merged, "
            "file a new task that depends on it: "
            f"`foreman task add {task.project_id} --title ... --criteria ... --depends-on {name}`. "
            "If what it merged is wrong, report a finding against it: "
            f"`foreman finding add {task.project_id} --title ... --severity S1..S4 --task {name}`."
        )

    def _refuse_deleting_what_ran(self, task: Task) -> None:
        """Refuse to delete a task a step has started for, or whose merge is recorded."""

        why = self._why_never_deleted(task)
        if why is None:
            return
        name = task.task_key or task.id
        raise MutationError(
            f"Task {name} is not deleted: {why}, and its runs and events stay on record. "
            f"Cancel it instead: `foreman task cancel {name}` (Close, then Cancel, in the "
            "dashboard). Only a task no step has started for is deleted."
        )

    def _refuse_naming_after_start(self, task: Task) -> None:
        """Refuse a change of the workflow a task names: its first step has started, and pinned one."""

        instance = self.store.workflow_instance("task", task.id)
        name = task.task_key or task.id
        which = (
            f" It runs through {instance.workflow_id!r} ({instance.describe_choice()})."
            if instance is not None
            else ""
        )
        raise MutationError(
            f"Task {name} has started: its workflow was chosen when its first step started, "
            f"and it keeps it.{which}"
        )

    def edit_task(
        self,
        task: Task,
        changes: Mapping[str, Any],
        *,
        valid_steps: set[str] | None = None,
    ) -> dict[str, Any]:
        """Change a task's fields; return the fields that changed, new values.

        ``changes`` names fields of ``TASK_EDIT_FIELDS``. An edit to a task an
        agent is working on (in progress or blocked) is recorded as
        ``human.task_edited`` so the next step can account for it; so is any
        edit made through a proposal. ``valid_steps`` are the workflow's step
        ids, for checking per-step overrides.

        An edit is allowed while a step runs, so it does not take the task's
        hold: it writes the fields it changes and no other column, and
        ``task`` is then the task as stored (:meth:`_write_edit`).
        """

        unknown = sorted(set(changes) - set(TASK_EDIT_FIELDS))
        if unknown:
            raise MutationError(f"Unknown task fields: {unknown}")
        read = self._stored_for_edit(task)
        return self._write_edit(task, read, self._edited_values(read, changes, valid_steps))

    def reorder_task(self, task: Task, direction: str) -> list[Task]:
        """Move a task not started one place earlier (``up``) or later (``down``) among its sprint's; return their order.

        The engine starts a sprint's ``todo`` tasks by priority and then in
        their order, so a task that passes one of another priority takes that
        priority: no other task's changes. Moving the first one up or the last
        one down changes nothing. What a task waits for still holds it,
        wherever it stands. Read and written in one transaction, which has the
        writers' lock: a task that starts meanwhile is refused, not moved.
        """

        if direction not in ("up", "down"):
            raise MutationError("direction must be 'up' or 'down'.")
        with self._one_transaction():
            stored = self._stored_for_edit(task)
            name = stored.task_key or stored.id
            sprint = self.store.get_sprint(stored.sprint_id)
            if sprint is None or sprint.is_backlog:
                raise MutationError(f"Task {name} is in no sprint; its place in the backlog is its priority.")
            if stored.status != "todo":
                raise MutationError(f"Task {name} is {stored.status}: only a task not started has a place in the order.")
            waiting = self.store.list_tasks(sprint_id=sprint.id, statuses=("todo",))
            position = next(index for index, entry in enumerate(waiting) if entry.id == stored.id)
            target = position - 1 if direction == "up" else position + 1
            if target < 0 or target >= len(waiting):
                return waiting
            moved, passed = waiting[position], waiting[target]
            waiting[position], waiting[target] = passed, moved
            before = {entry.id: (entry.priority, entry.order_index) for entry in waiting}
            moved.priority = passed.priority
            # The places the tasks had, each now its own: equal ones, which
            # the time a task was made parted, would not hold the new order.
            last = None
            for entry, place in zip(waiting, sorted(entry.order_index for entry in waiting)):
                last = entry.order_index = place if last is None or place > last else last + 1
            self.store.write_task_order(
                [
                    (entry.id, entry.priority, entry.order_index)
                    for entry in waiting
                    if (entry.priority, entry.order_index) != before[entry.id]
                ]
            )
        return waiting

    def _edited_values(
        self, task: Task, changes: Mapping[str, Any], valid_steps: set[str] | None
    ) -> dict[str, Any]:
        """The fields of ``changes`` checked, each as a task holds it. Reads git; writes nothing."""

        values: dict[str, Any] = {}
        if "title" in changes:
            title = str(changes["title"] or "").strip()
            if not title:
                raise MutationError("Task title cannot be empty.")
            values["title"] = title
        if "task_type" in changes:
            task_type = str(changes["task_type"])
            if task_type not in TASK_TYPES:
                raise MutationError(
                    f"Unsupported task type: {task_type}. Expected one of: {', '.join(TASK_TYPES)}."
                )
            values["task_type"] = task_type
        if "acceptance_criteria" in changes:
            criteria = changes["acceptance_criteria"]
            values["acceptance_criteria"] = str(criteria).strip() if criteria else None
        if "rests_on" in changes:
            values["rests_on"] = self._name_documents(
                self.store.get_project(task.project_id), changes["rests_on"], task.rests_on
            )
        if "labels" in changes:
            values["labels"] = self._check_labels(
                self.store.get_project(task.project_id), changes["labels"], task.labels
            )
        if "description" in changes:
            description = changes["description"]
            values["description"] = str(description).strip() if description is not None else None
        if "priority" in changes:
            try:
                values["priority"] = int(changes["priority"])
            except (TypeError, ValueError) as exc:
                raise MutationError("Priority must be an integer.") from exc
        if "depends_on_task_ids" in changes:
            values["depends_on_task_ids"] = self._checked_dependencies(
                task, changes["depends_on_task_ids"]
            )
        if "workflow" in changes:
            values["workflow"] = self._check_named_workflow(
                self.store.get_project(task.project_id), changes["workflow"]
            )
        if "executor_overrides" in changes:
            try:
                values["executor_overrides"] = validate_executor_overrides(
                    changes["executor_overrides"], valid_steps=valid_steps
                )
            except ValueError as exc:
                raise MutationError(str(exc)) from exc
        return values

    def _stored_for_edit(self, task: Task) -> Task:
        """The task as it is stored now; an edit never brings a deleted one back."""

        stored = self.store.get_task(task.id)
        if stored is None:
            raise MutationError(f"Task {task.task_key or task.id} is gone.")
        return stored

    def _write_edit(self, task: Task, read: Task, values: Mapping[str, Any]) -> dict[str, Any]:
        """Write the ``values`` that differ from the stored task, and only those columns.

        The row is read again in the transaction that writes, so what differs,
        whether the task has started and whether the edit is announced are
        judged on the task as it is, not as the caller read it. ``read`` is
        the task the values were made from: its documents keep their recorded
        commits, so a list made from another one is refused. ``task`` becomes
        the stored task with the edit; a refused edit leaves it as it was.
        Returns the fields that changed, new values.
        """

        with self._one_transaction():
            stored = self._stored_for_edit(task)
            edited = {
                name: value
                for name, value in values.items()
                if value != getattr(stored, _EDIT_ATTRIBUTES.get(name, name))
            }
            if "depends_on_task_ids" in edited and stored.status not in _DEPENDENCY_EDIT_STATUSES:
                raise MutationError(
                    f"Task {task.id!r} is {stored.status}: what it waits for can only "
                    "change before it starts."
                )
            if "rests_on" in edited and stored.rests_on != read.rests_on:
                raise MutationError(
                    f"The documents task {task.task_key or task.id} rests on were changed "
                    "meanwhile; nothing was changed. Look at it again."
                )
            # Written apart: it may change only while the task has no instance.
            if "workflow" in edited and not self.store.set_task_named_workflow(
                task.id, edited["workflow"]
            ):
                self._refuse_naming_after_start(task)
            self.store.write_task_edit(
                task.id, {name: value for name, value in edited.items() if name != "workflow"}
            )
            for name, value in edited.items():
                setattr(stored, _EDIT_ATTRIBUTES.get(name, name), value)
            changed = dict(edited)
            if "rests_on" in changed:
                changed["rests_on"] = [ref.as_dict() for ref in stored.rests_on]
            if changed and (stored.status in _EDIT_AUDITED_STATUSES or self.proposal_id):
                self._audit(stored, "human.task_edited", step="edit", changed_fields=changed)
        for field in dataclasses.fields(task):
            setattr(task, field.name, getattr(stored, field.name))
        return changed

    def restamp_document(self, task: Task, document: object) -> dict[str, Any]:
        """Mark one document the task rests on as read at the default branch's commit now.

        ``document`` names the entry (``path``, ``path#heading`` or a mapping).
        It is how a person ends a "changed since it was named" notice after
        reading the change: the entry's commit becomes the branch's commit
        now, and its heading stays. The file must still be on the branch.
        Returns the fields that changed, as ``edit_task`` does, and is written
        and audited the same way.
        """

        read = self._stored_for_edit(task)
        project = self.store.get_project(read.project_id)
        try:
            target = parse_entry(document)
            if project is None:
                raise RestsOnError("The task's project does not exist.")
            documents = rests_on_repo.restamp_document(
                project.repo_path, project.default_branch, read.rests_on, target
            )
        except RestsOnError as exc:
            raise MutationError(str(exc)) from exc
        return self._write_edit(task, read, {"rests_on": documents})

    def _checked_dependencies(self, task: Task, value: Any) -> list[str]:
        """The tasks ``task`` is to wait for, checked: real, its project's, no loop."""

        if value is None:
            return []
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise MutationError("Dependencies must be a list of task ids.")
        wanted: list[str] = []
        for entry in value:
            dep_id = str(entry).strip()
            if not dep_id or dep_id in wanted:
                continue
            if dep_id == task.id:
                raise MutationError("A task cannot wait for itself.")
            dependency = self._task_named(task.project_id, dep_id)
            if dependency is None:
                raise MutationError(f"Dependency task not found in this project: {dep_id}")
            dep_id = dependency.id
            if dep_id in wanted:
                continue
            if dep_id == task.id:
                raise MutationError("A task cannot wait for itself.")
            if self._waits_for(dependency, task.id):
                raise MutationError(
                    f"Task {dep_id!r} already waits for {task.id!r}, directly or through "
                    "other tasks; making each wait for the other would stop both."
                )
            wanted.append(dep_id)
        return wanted

    def _task_named(self, project_id: str, name: str) -> Task | None:
        """The project's task with this id, or with this key (``FOR-56``): a person types the key."""

        found = self.store.get_task(name)
        if found is None:
            found = self.store.task_by_key(project_id, name)
        return found if found is not None and found.project_id == project_id else None

    def _waits_for(self, task: Task, target_id: str) -> bool:
        """Whether ``task`` waits for ``target_id``, directly or through others."""

        seen: set[str] = set()
        pending = list(task.depends_on_task_ids or [])
        while pending:
            dep_id = pending.pop()
            if dep_id == target_id:
                return True
            if dep_id in seen:
                continue
            seen.add(dep_id)
            dependency = self.store.get_task(dep_id)
            if dependency is not None:
                pending.extend(dependency.depends_on_task_ids or [])
        return False

    def record_guidance(self, task: Task, text: str) -> Event:
        """Record a guidance note the task's next agent step reads (``human.message``)."""

        clean = (text or "").strip()
        if not clean:
            raise MutationError("Guidance text is required.")
        return self._audit(task, "human.message", step="message", text=clean)

    def set_responsible(self, task: Task, person_id: str | None) -> Task:
        """Name the person responsible for a task, or nobody: the project's owners.

        An owner names anyone of the project. A member only gives up a task
        that is theirs: taking one over would let them approve its merge,
        which is its responsible person's or an owner's (ADR-0050 sections 2
        and 3). Handing over between members is section 6's.
        """

        current = self.store.get_task(task.id) or task
        named = self._responsible_for_new(task.project_id, person_id) if person_id else None
        if named == current.responsible_id:
            return current
        gives_up_own = (
            named is None
            and self.person is not None
            and current.responsible_id == self.person.id
        )
        if not gives_up_own:
            self._require(
                task.project_id, authority.OWNER, to="name a task's responsible person"
            )
        with self._one_transaction():
            self.store.set_task_responsible(task.id, named)
            changed = self.store.get_task(task.id) or current
            self._audit(
                changed,
                "task.responsible_changed",
                step="responsible",
                responsible_id=named,
                was=current.responsible_id,
            )
        return changed

    def add_task(
        self,
        sprint: Sprint,
        *,
        title: str,
        task_type: str = "feature",
        description: str | None = None,
        acceptance_criteria: str | None = None,
        depends_on: Sequence[str] = (),
        order_index: int | None = None,
        rests_on: object = None,
        labels: object = None,
        responsible: object = THE_FILER,
    ) -> Task:
        """Add a task to the end of a sprint's queue.

        Work for the backlog is filed with ``file_task`` (ADR-0021); a sprint's
        own task is added here, from ``foreman task add``, the dashboard and a
        new sprint's first tasks alike. ``depends_on`` names tasks of the same
        project.
        """

        if sprint.is_backlog:
            raise MutationError(
                f"{sprint.id} is the backlog, not a sprint. File work into it with "
                f"`foreman backlog add {sprint.project_id}`."
            )
        clean = (title or "").strip()
        if not clean:
            raise MutationError("Task title is required.")
        if task_type not in TASK_TYPES:
            raise MutationError(
                f"Unsupported task type: {task_type}. Expected one of: {', '.join(TASK_TYPES)}."
            )
        depends_on_ids: list[str] = []
        for raw in depends_on:
            dep_id = str(raw).strip()
            if not dep_id:
                continue
            dependency = self._task_named(sprint.project_id, dep_id)
            if dependency is None:
                raise MutationError(
                    f"Dependency task {dep_id} not found in project {sprint.project_id}."
                )
            if dependency.id not in depends_on_ids:
                depends_on_ids.append(dependency.id)
        if order_index is None:
            existing = self.store.list_tasks(sprint_id=sprint.id)
            order_index = max((item.order_index for item in existing), default=-1) + 1
        task = Task(
            id=slug_id("task", clean, self.store.get_task),
            sprint_id=sprint.id,
            project_id=sprint.project_id,
            title=clean,
            task_type=task_type,  # type: ignore[arg-type]
            acceptance_criteria=(acceptance_criteria or "").strip() or None,
            description=(description or "").strip() or None,
            rests_on=self._name_documents(
                self.store.get_project(sprint.project_id), rests_on
            )
            if rests_on
            else [],
            labels=self._check_labels(self.store.get_project(sprint.project_id), labels),
            depends_on_task_ids=depends_on_ids,
            order_index=order_index,
            created_by=self.role,
            responsible_id=self._responsible_for_new(sprint.project_id, responsible),
            created_at=self._now().isoformat(),
        )
        return self.join_sprint_pause(self.store.save_task(task))
