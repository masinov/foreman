"""Tasks: one task as its page shows it, creating and editing one, and a
person's actions on it, each through ``foreman.mutations``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from ..definitions.task_workflow import describe_task_workflow, task_workflow
from ..history.blocks import blocked_kind
from ..history.worktree_kept import kept_worktree_of
from ..definitions.roles import RoleLoadError
from ..definitions.workflows import WorkflowLoadError
from ..domain.given import STEP_SENT, given_by_run
from ..domain.guidance import guidance_notes
from ..domain.gate_version import PLAN_APPROVAL, GateVersion
from ..domain.models import (
    Event,
    Project,
    Task,
)
from ..domain.labels import unknown_labels
from ..domain.policy import PolicyMatrix, describe_resolution
from ..domain.resources import HOLD_KIND_COMMAND
from ..domain.rests_on import RestsOnError
from ..domain.settings import SettingsError, settings_of
from ..engine.builtins.completion import merge_refusals
from ..engine.document_changes import changes_by_document
from ..engine.plan import plan_payload
from ..mutations import THE_FILER, MutationError
from ..mutations.gates import GateVersionChanged, GateVersionInvalid
from ..repo.frozen import branch_head, judge_touched
from ..repo.git import GitError
from ..repo.rests_on import default_branch_commit
from .actors import PeopleShown, named_person
from .base import Service
from .errors import (
    ActionFailedError,
    InvalidRequestError,
    NotFoundError,
    VersionChangedError,
)
from .findings import findings_of_tasks, findings_reported_on_tasks
from .notes import read_note, resolve_about
from .resources import resource_waits, resources_made_by_task
from .running import backend_waits, now_running
from .task_finish import run_actors, task_finish
from .task_models import test_counts
from .views import HoldReader, dependencies_of, needed_by, start_waits, task_filed_from, task_source, waits_for
from .workspace import foreman_starts_backlog_work


def _serialize_completion_evidence(evidence: "Any") -> dict[str, Any] | None:
    """Serialize a ``CompletionEvidence`` for the task detail payload.

    Returns ``None`` when the task has no evidence yet (the common case before a
    decision role runs).
    """
    if evidence is None:
        return None
    return {
        "proof_status": evidence.proof_status,
        "head_sha": evidence.head_sha,
        "tests_status": evidence.tests_status,
        "tested_sha": evidence.tested_sha,
        "test_exit_code": evidence.test_exit_code,
        "test_duration_seconds": evidence.test_duration_seconds,
        "tests_passed_later": evidence.tests_passed_later,
        "tests_plan_checks": evidence.tests_plan_checks,
        "plan_checks_before": evidence.plan_checks_before,
        "review_outcome": evidence.review_outcome,
        "reviewed_sha": evidence.reviewed_sha,
        "security_review_outcome": evidence.security_review_outcome,
        "security_reviewed_sha": evidence.security_reviewed_sha,
        "outstanding": list(evidence.outstanding),
        "criteria_count": evidence.criteria_count,
        "criteria_addressed": evidence.criteria_addressed,
        "criteria_partially_addressed": evidence.criteria_partially_addressed,
        "criteria_checklist": list(evidence.criteria()),
        "changed_files": list(evidence.changed_files),
        "branch_diff_stat": evidence.branch_diff_stat,
        "builtin_test_passed": evidence.builtin_test_passed,
        "builtin_test_detail": evidence.builtin_test_detail,
        "failure_reasons": list(evidence.failure_reasons),
        "built_at": evidence.built_at,
    }


def _humanize(identifier: str | None) -> str:
    """A step id as Activity names it: "code_review" is "Code review"."""

    words = re.sub(r"[_-]+", " ", str(identifier or "")).strip()
    return words[:1].upper() + words[1:]


def decision_sentence(
    task: Task,
    *,
    sent_back: bool,
    next_step: str | None,
    engine_resident: bool,
    held: bool = False,
    version: GateVersion | None = None,
    version_named: bool = False,
) -> str:
    """The one sentence an approval or a send-back is answered with.

    The dashboard builds the same sentence (``decisionSentence`` in the
    frontend); the CLI and other systems read this one. A task a user holds
    goes on when resumed (ADR-0043); one with no worker, when a worker runs.
    An approval says the version it was recorded against: "at abc1234" when
    the request named it, "(recorded at abc1234)" when it did not; a plan's
    is "plan abc1234".
    """

    name = task.task_key or task.title
    step = _humanize(next_step)
    if sent_back:
        return f"Sent {name} back to {step}." if step else f"Sent {name} back."
    short = version.short if version is not None else None
    if short:
        what = f"plan {short}" if version.kind == PLAN_APPROVAL else short
        name = f"{name} at {what}" if version_named else f"{name} (recorded at {what})"
    if not step:
        return f"Approved {name}."
    if held:
        return f"Approved {name}. It goes on with {step} on Resume."
    if engine_resident:
        return f"Approved {name}. Foreman goes on with {step}."
    return f"Approved {name}. It waits at {step} until a worker runs."


class TaskService(Service):
    """Tasks: one task as its page shows it, creating, editing, and a person's actions on it."""

    def _rests_on(self, task: Task) -> list[dict[str, Any]]:
        """The documents the task rests on; one that a merge changed since it was named says which."""

        changes = changes_by_document(self.store, task) if task.rests_on else {}
        # Where "Mark as read" would stamp a changed document: the default
        # branch's commit now. Asked only when something changed.
        now_at: str | None = None
        project = self.store.get_project(task.project_id) if changes else None
        if project is not None:
            try:
                now_at = default_branch_commit(project.repo_path, project.default_branch)
            except RestsOnError:
                now_at = None
        items = []
        for ref in task.rests_on:
            item: dict[str, Any] = ref.as_dict()
            change = changes.get(ref.key)
            item["changed"] = (
                {
                    "commit": change.get("merge_sha"),
                    "task_key": change.get("merged_task_key") or None,
                    "at": change.get("timestamp"),
                    "default_commit": now_at,
                }
                if change
                else None
            )
            items.append(item)
        return items

    @staticmethod
    def _frozen_payload(task: Task, project: Project | None) -> dict[str, Any]:
        """What a task froze, the files changed since, and the branch head a person looks at.

        ``head`` is what an acceptance names (``expected_head``), so that it
        accepts the content that was shown and nothing newer.
        """

        payload = {key: value for key, value in task.frozen.as_dict().items() if key != "pins"}
        head = ""
        if task.frozen and project is not None and task.branch_name:
            try:
                head = branch_head(project.repo_path, task.branch_name) or ""
            except GitError:
                head = ""
        payload["head"] = head
        return payload

    @staticmethod
    def _unknown_labels(task: Task, project: Project | None) -> list[str]:
        """The task's labels its project does not name now."""

        if not task.labels:
            return []
        try:
            known = settings_of(project).labels if project is not None else {}
        except SettingsError:
            known = {}
        return unknown_labels(task.labels, known)

    def _dependencies(self, task: Task) -> list[dict[str, Any]]:
        """The tasks ``task`` waits for, named (see ``views.dependencies_of``)."""

        return dependencies_of(self.store, task)

    def _closed_by_hand(self, task: Task, events: list[Event]) -> dict[str, Any] | None:
        """Who marked a done task done and why, when a person did.

        A task the engine finished, or one reopened and finished by the
        engine since, has none: only the latest close counts.
        """

        if task.status != "done":
            return None
        latest = None
        for event in events:
            if event.event_type in ("human.task_completed", "human.task_reopened"):
                latest = event
        if latest is None or latest.event_type != "human.task_completed":
            return None
        return {
            "reason": latest.payload.get("reason"),
            "by": latest.payload.get("by"),
            "at": latest.timestamp,
        }

    def _starts_backlog_work(self, project_id: str) -> bool:
        project = self.store.get_project(project_id)
        return bool(project and foreman_starts_backlog_work(project))

    def get_task(self, task_id: str) -> dict[str, Any]:
        """Return one task detail payload including run history."""

        task = self._require_task(task_id)

        project = self.store.get_project(task.project_id)
        gates = self._gate_steps(task)
        events = self.store.list_events(task_id=task.id)

        # How many tests each test step ran, from its last test record (ADR-0035).
        reports = {
            event.run_id: event.payload.get("report")
            for event in sorted(events, key=lambda e: e.timestamp)
            if event.event_type == "engine.test_run"
        }
        runs_data = []
        runs = self.store.list_runs(task_id=task.id)
        # Who did a run a person did: the gate's decider, the hand merge's merger.
        actors = run_actors(self.store, runs)
        facts = self.store.facts(task.id)
        given = given_by_run(facts)
        sent = given_by_run(facts, name=STEP_SENT)
        for run in runs:
            counts = test_counts(reports.get(run.id))
            runs_data.append(
                {
                    "id": run.id,
                    "role_id": run.role_id,
                    "workflow_step": run.workflow_step,
                    "agent_backend": run.agent_backend,
                    "actor": actors.get(run.id),
                    "status": run.status,
                    "outcome": run.outcome,
                    "outcome_detail": run.outcome_detail,
                    "token_count": run.token_count,
                    "token_usage": run.token_usage.as_dict(),
                    "cost_usd": run.cost_usd,
                    "duration_ms": run.duration_ms,
                    "created_at": run.created_at,
                    "started_at": run.started_at,
                    "completed_at": run.completed_at,
                    "model": run.model,
                    "session_id": run.session_id,
                    "branch_name": run.branch_name,
                    "commit_sha": run.commit_sha,
                    "record": run.record,
                    # The version of its role's definition it ran with (ADR-0053).
                    "role_digest": run.role_digest,
                    "tests": counts.model_dump() if counts is not None else None,
                    # What it was given: its prompt's parts, each with its
                    # digest, and the files written for it (ADR-0053 decision 3).
                    "given": given.get(run.id),
                    # What its attempts were sent, when not the prompt as handed over.
                    "sent": sent.get(run.id),
                }
            )

        sprint = self.store.get_sprint(task.sprint_id)
        running = next((run for run in runs if run.status == "running"), None)
        return {
            "id": task.id,
            "project_id": task.project_id,
            "sprint_id": task.sprint_id,
            "task_key": task.task_key,
            "title": task.title,
            "status": task.status,
            # A "Run next" the engine has not started yet.
            "run_next": task.id in self.store.run_requested_task_ids(task.project_id),
            # In the backlog: a request, backlog work or declined (ADR-0021, ADR-0028).
            "in_backlog": sprint is not None and sprint.is_backlog,
            # Whether accepting a request has an effect in this project.
            "foreman_starts_backlog_work": self._starts_backlog_work(task.project_id),
            "task_type": task.task_type,
            "description": task.description,
            "priority": task.priority,
            "branch_name": task.branch_name,
            "worktree_path": task.worktree_path,
            # A finished task's copy that was not removed, and the work on no branch it holds.
            "worktree_kept": kept_worktree_of(self.store, task),
            "assigned_role": task.assigned_role,
            "created_by": task.created_by,
            # Which step of which sprint created it, and from what (ADR-0053
            # decision 5); None for a task a person, an agent or a system filed.
            "created_by_step": (
                origin.as_dict() if (origin := self.store.task_origin(task.id)) is not None else None
            ),
            # The person responsible, or nothing: the project's owners (ADR-0050 section 3).
            "responsible": PeopleShown(self.store).of(task.responsible_id),
            "created_at": task.created_at,
            "blocked_reason": task.blocked_reason,
            # A user's hold on the task, or on its sprint or the workspace
            # (ADR-0043), and whether a step of it is running (Stop).
            "hold": HoldReader(self.store).hold(task),
            "step_running": running is not None,
            # The step that runs now, as a sprint's row says it: since when, on
            # which worker (none: on the server), and the last thing it did.
            "running": now_running(self.store, {task.id: running}).get(task.id) if running else None,
            # The unfinished tasks it waits for, by key, and the backend its next
            # step needs whose usage window is spent.
            "waits_for": waits_for(self.store, task),
            "waits_for_backend": (
                backend_waits(self.store, task.project_id, now=self._now()).get(task.id)
                if task.status in ("todo", "in_progress") and not running
                else None
            ),
            # The resources its step waits for, and those a command of its running step does.
            "waits_for_resources": resource_waits(self.store, project_id=task.project_id).get(task.id),
            "command_waits_for_resources": (
                resource_waits(self.store, project_id=task.project_id, kind=HOLD_KIND_COMMAND).get(task.id)
                if running
                else None
            ),
            "acceptance_criteria": task.acceptance_criteria,
            # The planner's plan: each criterion with its check, and the expected files.
            "plan": plan_payload(
                self.store.list_runs(task_id=task.id), self.store.list_events(task_id=task.id)
            ),
            "rests_on": self._rests_on(task),
            "labels": list(task.labels),
            # The findings accepted into it (ADR-0045), each with its state,
            # and the findings reported while this task ran.
            "findings": findings_of_tasks(self.store, [task]).get(task.id, []),
            # The resources it made that are still recorded, whatever became of the task.
            "resources_made": resources_made_by_task(self.store, task),
            "reported_findings": findings_reported_on_tasks(self.store, [task]).get(task.id, []),
            # What a freezing step froze, and the frozen files later steps changed.
            "frozen": self._frozen_payload(task, project),
            # Labels the project no longer names (or whose setting is unreadable).
            "unknown_labels": self._unknown_labels(task, project),
            # The workflow it runs through: the one it started with, its digest,
            # and whether the project's has changed since (ADR-0053 decision 1).
            "workflow": describe_task_workflow(self.store, task).as_dict(),
            "workflow_current_step": task.workflow_current_step,
            "step_visit_counts": task.step_visit_counts or {},
            "depends_on_task_ids": task.depends_on_task_ids or [],
            "dependencies": self._dependencies(task),
            # What waits for it, so a user sees what holding it holds (ADR-0043).
            "needed_by": needed_by(self.store, task),
            # Why the engine did not start it, as it recorded it (ADR-0053 decision 6).
            "start_wait": (
                start_waits(self.store, task.project_id).get(task.id) if task.status == "todo" else None
            ),
            "executor_overrides": task.executor_overrides or {},
            "awaiting_human_gate": self._at_human_gate(task, gates),
            "gate_policy": self._gate_policy(task, gates),
            # What a person at the gate is looking at, to name in the decision.
            "gate_version": self._gate_version(task, project, gates),
            "blocked_kind": blocked_kind(task, self.store),
            # Its block's record: the kind, the step, what carrying on needs.
            "block": task.block.as_dict() if task.status == "blocked" and task.block is not None else None,
            # The question an agent asked, while the task waits for the answer.
            "question": self._pending_question(task),
            "completion_evidence": _serialize_completion_evidence(task.completion_evidence),
            "guidance": [
                {
                    "event_id": note.event_id,
                    "text": note.text,
                    "recorded_at": note.recorded_at,
                    "delivered": note.delivered,
                    "delivered_at": note.delivered_at,
                    "delivered_role": note.delivered_role,
                    "delivered_step": note.delivered_step,
                }
                for note in guidance_notes(events)
            ],
            "closed_by_hand": self._closed_by_hand(task, events),
            # How a done task finished: merged by Foreman or by a person, or closed by hand.
            "finished": task_finish(self.store, task),
            "source": task_source(task),
            "filed_from": task_filed_from(self.store, events),
            "policy": describe_resolution(
                PolicyMatrix.for_project(project).resolve_task(task)
            )
            if project is not None
            else {},
            "totals": self.store.run_totals(task_id=task_id),
            "runs": runs_data,
        }

    def set_responsible(self, task_id: str, *, responsible: object) -> dict[str, Any]:
        """Name a task's responsible person (an id or a login), or nobody with ``None``."""

        task = self._require_task(task_id)
        named = named_person(self.store, responsible)
        try:
            self._mutations().set_responsible(task, named if isinstance(named, str) else None)
        except MutationError as exc:
            raise InvalidRequestError(str(exc), field="responsible") from exc
        return self.get_task(task.id)

    def create_task(
        self,
        sprint_id: str,
        *,
        title: str,
        task_type: str = "feature",
        acceptance_criteria: str | None = None,
        description: str | None = None,
        depends_on: list[str] | None = None,
        rests_on: list[Any] | None = None,
        labels: list[str] | None = None,
        responsible: object = THE_FILER,
    ) -> dict[str, Any]:
        """Create one task in a sprint.

        Mirrors the ``foreman task add`` CLI surface: optional ``description``,
        and ``depends_on`` task ids (validated to exist in the same project).
        """

        sprint = self._require_sprint(sprint_id)
        try:
            task = self._mutations().add_task(
                sprint,
                title=title,
                task_type=task_type,
                acceptance_criteria=acceptance_criteria,
                description=description,
                depends_on=depends_on or (),
                rests_on=rests_on,
                labels=labels,
                responsible=named_person(self.store, responsible),
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {
            "id": task.id,
            "task_key": task.task_key,
            "title": task.title,
            "status": task.status,
            "task_type": task.task_type,
            "acceptance_criteria": task.acceptance_criteria,
            "description": task.description,
            "rests_on": [ref.as_dict() for ref in task.rests_on],
            "labels": list(task.labels),
            "depends_on_task_ids": task.depends_on_task_ids,
            "order_index": task.order_index,
            "created_at": task.created_at,
        }

    def update_task_fields(self, task_id: str, *, updates: dict[str, Any]) -> dict[str, Any]:
        """Apply allowed field updates to one task and return its detail payload.

        Emits a ``human.task_edited`` event when the task is in-progress or
        blocked so the change is visible in the activity stream and the agent
        can account for it on its next run.
        """

        task = self._require_task(task_id)
        try:
            self._mutations().edit_task(
                task,
                updates,
                valid_steps=(
                    self._task_workflow_step_ids(task)
                    if "executor_overrides" in updates
                    else None
                ),
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc

        return self.get_task(task.id)

    def reorder_task(self, task_id: str, *, direction: str) -> dict[str, Any]:
        """Move a task not started one place up or down among its sprint's; return their order."""

        task = self._require_task(task_id)
        try:
            waiting = self._mutations().reorder_task(task, direction)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"id": task.id, "todo_order": [entry.id for entry in waiting]}

    def restamp_document(self, task_id: str, *, path: str, heading: str = "") -> dict[str, Any]:
        """Mark one document the task rests on as read at the default branch's commit now
        (see ``Mutations.restamp_document``); return the task's detail."""

        task = self._require_task(task_id)
        try:
            self._mutations().restamp_document(task, {"path": path, "heading": heading})
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.get_task(task.id)

    def _task_workflow_step_ids(self, task: Task) -> set[str] | None:
        """Return the step ids of the task's workflow (the one it started with), or ``None`` if unresolved."""

        try:
            workflow = task_workflow(self.store, task)
        except (RoleLoadError, WorkflowLoadError):
            return None
        if workflow is None:
            return None
        return {step.id for step in workflow.steps}

    def accept_task(self, task_id: str) -> dict[str, Any]:
        """Accept one filed task (see ``Mutations.accept_task``)."""

        task = self._require_task(task_id)
        try:
            self._mutations().accept_task(task)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.get_task(task.id)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        """Cancel one task that is not already done or cancelled."""

        task = self._require_task(task_id)
        if task.status == "cancelled":
            raise InvalidRequestError(
                f"Cannot cancel a task with status '{task.status}'."
            )
        try:
            removal = self._mutations().cancel_task(task)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {
            "status": "cancelled",
            "task_id": task.id,
            "title": task.title,
            "completed_at": task.completed_at,
            "removed_worktree": removal.removed_worktree,
        }

    def block_task(
        self, task_id: str, *, reason: str, requested_by: str | None = None
    ) -> dict[str, Any]:
        """Park one task with a reason a person gave (see ``Mutations.block_task``)."""

        task = self._require_task(task_id)
        normalized = (reason or "").strip()
        if not normalized:
            raise InvalidRequestError("Say why the task is blocked.")
        try:
            self._mutations(requested_by).block_task(task, normalized)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.get_task(task.id)

    def unblock_task(
        self,
        task_id: str,
        *,
        note: str | None = None,
        reset_visits: bool = False,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """Return a blocked task to the queue (see ``Mutations.unblock_task``).

        ``note`` is guidance for the next agent step: it is recorded the way
        ``create_human_message`` records it, after the task is back in the
        queue, so a refused unblock records nothing.
        """

        task = self._require_task(task_id)
        try:
            self._mutations(requested_by).unblock_task(
                task, reset_visits=reset_visits, reason=note
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        if note and note.strip():
            self.create_human_message(task.id, text=note)
        return self.get_task(task.id)

    def move_task(
        self,
        task_id: str,
        *,
        to_step: str,
        reason: str,
        pass_over: list[str] | None = None,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """Move a task to a step of its workflow, with a reason (see ``Mutations.move_task_to_step``).

        The task as it is after, with the move recorded (``transition``).
        """

        task = self._require_task(task_id)
        if not (reason or "").strip():
            raise InvalidRequestError("Say why the task is moved: a reason is required.")
        try:
            moved = self._mutations(requested_by).move_task_to_step(
                task,
                to_step,
                reason=reason,
                pass_over=pass_over or (),
                merge_refusals=lambda project, judged: merge_refusals(self.store, project, judged),
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {**self.get_task(task.id), "transition": moved.transition.as_dict()}

    def set_block_scope(
        self, task_id: str, *, scope: str, requested_by: str | None = None
    ) -> dict[str, Any]:
        """Change what a blocked task's block holds (see ``Mutations.set_block_scope``)."""

        task = self._require_task(task_id)
        try:
            self._mutations(requested_by).set_block_scope(task, scope)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.get_task(task.id)

    def accept_frozen(
        self,
        task_id: str,
        *,
        paths: list[str] | None = None,
        expected_head: str | None = None,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """Accept a change to frozen files (see ``Mutations.accept_frozen``)."""

        task = self._require_task(task_id)
        try:
            self._mutations(requested_by).accept_frozen(
                task, paths=paths, expected_head=expected_head or ""
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.get_task(task.id)

    def touched_frozen(self, task_id: str) -> dict[str, Any]:
        """Return the frozen files touched by ``task_id`` and its current branch head."""

        task = self._require_task(task_id)
        project = self.store.get_project(task.project_id)
        head = ""
        touched: list[str] = []
        if task.frozen and project is not None and task.branch_name:
            try:
                head = branch_head(project.repo_path, task.branch_name) or ""
                touched = judge_touched(project.repo_path, task, project.default_branch)
            except GitError as exc:
                raise ActionFailedError(f"Git could not say what is touched: {exc}") from exc
        return {
            "task_id": task.id,
            "task_key": task.task_key,
            "title": task.title,
            "branch_name": task.branch_name,
            "head": head,
            "frozen_commit": task.frozen.commit if task.frozen else None,
            "touched": touched,
        }

    def complete_task(
        self,
        task_id: str,
        *,
        reason: str,
        merged: str | None = None,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """Mark one task done by hand (see ``Mutations.complete_task``)."""

        task = self._require_task(task_id)
        normalized = (reason or "").strip()
        if not normalized:
            raise InvalidRequestError("Say why the task is done.")
        merged_commit = (merged or "").strip() or None
        was_done = task.status == "done"
        try:
            self._mutations(requested_by).complete_task(task, normalized, merged=merged_commit)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        payload = self.get_task(task.id)
        if merged_commit:
            merge = self.store.last_recorded_merge(task.id)
            payload["was_done"] = was_done
            payload["merge"] = dict(merge.payload) if merge is not None else None
        return payload

    def correct_merge(
        self,
        task_id: str,
        *,
        merged: str,
        reason: str,
        requested_by: str | None = None,
    ) -> dict[str, Any]:
        """Correct a merged task's recorded merge commit (see ``Mutations.correct_merge``).

        The task as it is, with the correction recorded (``correction``).
        """

        task = self._require_task(task_id)
        if not (reason or "").strip():
            raise InvalidRequestError("Say why the recorded merge is corrected: a reason is required.")
        if not (merged or "").strip():
            raise InvalidRequestError("Name the commit the task was merged as.")
        try:
            event = self._mutations(requested_by).correct_merge(task, merged.strip(), reason)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {**self.get_task(task.id), "correction": dict(event.payload)}

    def waive_merge(
        self,
        task_id: str,
        *,
        waiver_type: str,
        reason: str,
        approved_by: str | None = None,
    ) -> dict[str, Any]:
        """Let a task merge past one check at its current commit (ADR-0053)."""

        task = self._require_task(task_id)
        try:
            move = self._mutations(approved_by).waive_merge(
                task,
                waiver_type=waiver_type,
                reason=reason,
                approved_by=approved_by,
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        passed = (move.passed_over or ({},))[0]
        return {
            "id": move.id,
            "task_id": task.id,
            "project_id": task.project_id,
            "waiver_type": waiver_type,
            "reason": move.reason,
            "actor": move.actor,
            "branch": passed.get("branch"),
            "commit": passed.get("commit"),
        }

    def revoke_waiver(self, waiver_id: str) -> dict[str, Any]:
        """Withdraw a merge waiver (or a move's pass-overs)."""

        try:
            move = self._mutations().revoke_waiver(waiver_id)
        except MutationError as exc:
            if "not found" in str(exc).lower():
                raise NotFoundError(str(exc)) from exc
            raise InvalidRequestError(str(exc)) from exc
        return {
            "id": waiver_id,
            "task_id": move.owner_id,
            "project_id": move.project_id,
            "revoked": True,
        }

    def reopen_task(self, task_id: str, *, requested_by: str | None = None) -> dict[str, Any]:
        """Return a done or cancelled task to the queue (see ``Mutations.reopen_task``)."""

        task = self._require_task(task_id)
        try:
            self._mutations(requested_by).reopen_task(task)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return self.get_task(task.id)

    def delete_task(self, task_id: str) -> dict[str, Any]:
        """Delete one task, its history, and the worktree it was working in."""

        task = self._require_task(task_id)
        project_id = task.project_id
        try:
            removal = self._mutations().delete_task(task)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        payload: dict[str, Any] = {"ok": "deleted", "task_id": task.id, "project_id": project_id}
        if removal.warning is not None:
            payload["warning"] = removal.warning
        return payload

    def approve_task(
        self, task_id: str, *, note: str | None = None, version: str | None = None
    ) -> dict[str, Any]:
        """Resume one human gate with an approval outcome.

        ``version`` is what the person saw (``gate_version`` of the task); an
        approval of a version that has changed is refused with the new one.
        """

        return self._decide_human_gate(task_id, outcome="approve", note=note, version=version)

    def deny_task(self, task_id: str, *, note: str | None = None) -> dict[str, Any]:
        """Resume one human gate with a denial outcome."""

        return self._decide_human_gate(task_id, outcome="deny", note=note)

    def _decide_human_gate(
        self, task_id: str, *, outcome: str, note: str | None, version: str | None = None
    ) -> dict[str, Any]:
        """Record a gate decision and leave the work to the project's engine.

        The web process never runs workflow steps: it holds neither the
        project's engine lock nor a task lease, and an agent step would block
        every other request for as long as it ran. The task is left at the
        step the decision leads to; a resident engine wakes on the change.
        """

        task = self._require_task(task_id)
        paused_step = task.workflow_current_step
        try:
            result = self._mutations().decide_gate(
                task, outcome, note, seen_version=version
            )
        except GateVersionChanged as exc:
            raise VersionChangedError(str(exc), exc.current.to_dict()) from exc
        except GateVersionInvalid as exc:
            raise InvalidRequestError(str(exc), field="version") from exc
        except MutationError as exc:
            raise ActionFailedError(f"Failed to {outcome}: {exc}") from exc
        resident = self.store.get_engine_lock(task.project_id) is not None
        updated = self.store.get_task(task.id) or task
        held = HoldReader(self.store).hold(updated) is not None
        return {
            "status": "approved" if outcome == "approve" else "denied",
            "task_id": task.id,
            "project_id": task.project_id,
            "paused_step": paused_step,
            "next_step": result.next_step,
            "task_status": updated.status,
            "workflow_current_step": updated.workflow_current_step,
            "blocked_reason": updated.blocked_reason,
            "deferred": result.deferred,
            "engine_resident": resident,
            "version": result.version.to_dict(),
            "version_named": result.version_named,
            # A user's hold on it (ADR-0043): the decision waits for Resume.
            "held": held,
            "message": decision_sentence(
                task,
                sent_back=outcome != "approve",
                next_step=result.next_step,
                engine_resident=resident,
                held=held,
                version=result.version,
                version_named=result.version_named,
            ),
        }

    def answer_question(
        self,
        task_id: str,
        *,
        option: int | None = None,
        text: str | None = None,
        requested_by: str | None = None,
        keep_note: str | None = None,
        note_text: str | None = None,
        note_until: str | None = None,
        note_for: Sequence[str] = (),
        note_for_all: bool = False,
    ) -> dict[str, Any]:
        """Answer the question a task waits on with an option, with words, or both.

        Recording is all this does: the step that asked runs again with the
        answer when the project's engine takes the task up. When ``keep_note``
        names what the note is about (``project``, ``worker:<name>``,
        ``resource:<name>`` or ``backend:<name>``), the answer is also kept
        as a note written by the person.
        """

        task = self._require_task(task_id)
        keep_note_about: tuple[str, str | None] | None = None
        if keep_note is not None:
            project = self._require_project(task.project_id)
            keep_note_about = resolve_about(self.store, project, keep_note)
        elif note_text is not None or note_until is not None or list(note_for) or note_for_all:
            raise InvalidRequestError(
                "Note options (note_text, note_until, note_for, note_for_all) require keep_note."
            )
        try:
            result = self._mutations(requested_by).answer_question(
                task,
                option=option,
                text=text,
                keep_note_about=keep_note_about,
                note_text=note_text,
                note_until=note_until,
                note_for=note_for,
                note_for_all=note_for_all,
            )
        except MutationError as exc:
            raise ActionFailedError(f"Failed to answer: {exc}") from exc
        resident = self.store.get_engine_lock(task.project_id) is not None
        held = HoldReader(self.store).hold(result.task) is not None
        name = task.task_key or task.title
        step = _humanize(result.step)
        if held:
            sentence = f"Answered {name}. {step} runs again on Resume."
        elif resident:
            sentence = f"Answered {name}. Foreman goes on with {step}."
        else:
            sentence = f"Answered {name}. {step} runs again when a worker runs."
        payload: dict[str, Any] = {
            "status": "answered",
            "task_id": task_id,
            "next_step": result.step,
            "engine_resident": resident,
            "held": held,
            "answer": result.answer,
            "message": sentence,
        }
        if result.note is not None:
            payload["note"] = read_note(self.store, result.note, now=self._now())
        return payload

    def create_human_message(self, task_id: str, *, text: str) -> dict[str, Any]:
        """Record one guidance note for a task.

        Recording is all this does. The engine puts the note into the prompt
        of the task's next agent step and marks it delivered then; a finished
        task has no next step, and the response says so instead of "sent".
        """

        task = self._require_task(task_id)
        if not text.strip():
            raise InvalidRequestError("Message text required")
        try:
            event = self._mutations().record_guidance(task, text)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        will_deliver = task.status not in {"done", "cancelled"}
        return {
            "status": "recorded",
            "event_id": event.id,
            "task_id": task_id,
            "will_deliver": will_deliver,
            "message": (
                "Recorded. The next agent step for this task will read it."
                if will_deliver
                else f"Recorded in the task's history. The task is {task.status}, "
                "so no agent step will read it."
            ),
        }
