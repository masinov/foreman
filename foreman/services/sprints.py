"""Sprints: the list, one sprint, its board and its activity, and its lifecycle.
"""

from __future__ import annotations

from ..definitions.sprint_workflow import sprint_workflow_shown

import json
import re
from typing import Any, Mapping, Sequence

from ..definitions.task_workflow import open_task_instances
from ..history.blocks import blocked_kind
from ..domain.models import (
    same_instant,
    TASK_TYPES,
    Run,
    Sprint,
    sprint_ready_to_finish,
)
from ..domain.resources import HOLD_KIND_COMMAND
from ..engine.control import describe_engine
from ..engine.limits import resolve_project_settings
from ..engine.selection import pulled_task_ids
from ..mutations import MutationError
from ..store.overview import SPRINT_LIST_ORDERS, SPRINT_LIST_STATUSES
from .base import Service
from .errors import InvalidRequestError, NotFoundError
from .task_finish import task_finish
from .resources import resource_waits
from .views import HoldReader, serialize_level_block, start_waits, task_source, waits_for
from .work_status import sprint_work_status

ACTIVITY_EVENT_LIMIT = 50

#: What a list says a running step does now: the agent's own words, or the file
#: it wrote. A command is often a whole script, and says little in a line.
TOLD_EVENTS = ("agent.message", "agent.file_change")

#: The most of the agent's words a list is given: it shows one line of them.
TOLD_CAP = 300


STREAM_BATCH_LIMIT = 100


STREAM_HEARTBEAT_SECONDS = 10.0


# Each tick now costs one data_version() check unless the DB actually changed, so
# we can poll more responsively without hammering the full sprint-events query.
STREAM_POLL_INTERVAL_SECONDS = 0.25


#: A task's working copy, which the path an agent's tool names may begin with.
_WORKING_COPY = re.compile(r"^.*/\.foreman/worktrees/[^/]+/")


def told_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """The last thing a running step did, as a list row is given it: ``{kind, text | tool, path}``, the path in the repository."""

    payload = json.loads(event["payload_json"] or "{}")
    if event["event_type"] == "agent.message":
        return {"kind": "agent.message", "text": str(payload.get("text") or "").strip()[:TOLD_CAP]}
    path = payload.get("path")
    return {
        "kind": event["event_type"],
        "tool": payload.get("tool"),
        "path": _WORKING_COPY.sub("", path) if isinstance(path, str) else None,
    }


#: The lines a change adds and removes, in its evidence's summary (``engine/evidence.py`` ``parse_numstat``).
_LINES_CHANGED = re.compile(r"\+(\d+), -(\d+)$")


def _lines_changed(evidence: "Any") -> dict[str, int] | None:
    """How many lines the task's branch adds and removes, from its completion evidence; None when not on record."""

    found = _LINES_CHANGED.search(evidence.branch_diff_stat or "") if evidence is not None else None
    return {"added": int(found[1]), "removed": int(found[2])} if found else None


def _serialize_task_checks(evidence: "Any") -> dict[str, Any] | None:
    """The completion evidence of a task, reduced to what a list row shows.

    ``tests`` and ``review`` are the evidence's own words (``passed``,
    ``failed``, ``approve``...), empty when that check did not run; ``commit``
    is the commit the evidence was built at. ``None`` when no evidence exists.
    """
    if evidence is None:
        return None
    return {
        "tests": evidence.tests_status or None,
        "review": evidence.review_outcome or None,
        "commit": evidence.head_sha or None,
    }


class SprintService(Service):
    """Sprints: the list, one sprint, its board and activity, and its lifecycle."""

    def list_project_sprints(
        self,
        project_id: str,
        *,
        statuses: Sequence[str] | None = None,
        query: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        order: str = "queue",
    ) -> dict[str, Any]:
        """Return sprint summaries for one project.

        Without arguments every sprint is returned, as it always was.
        ``statuses`` keeps only sprints in those states, ``query`` only those
        whose title (which carries the sprint number) or id contains it, and
        ``limit``/``offset`` select a page. ``total`` counts every sprint that
        matches, before paging. ``order`` is ``queue`` (the order they run in)
        or ``recent`` (most recently finished first, for finished sprints).
        """

        if order not in SPRINT_LIST_ORDERS:
            raise InvalidRequestError(
                f"order: unknown {order}; expected {', '.join(SPRINT_LIST_ORDERS)}."
            )

        unknown = sorted(set(statuses or ()) - set(SPRINT_LIST_STATUSES))
        if unknown:
            raise InvalidRequestError(
                f"status: unknown {', '.join(unknown)}; expected "
                f"{', '.join(SPRINT_LIST_STATUSES)}."
            )
        sprints, total = self.store.page_project_sprints(
            project_id,
            statuses=statuses,
            query=(query or "").strip() or None,
            limit=limit,
            offset=offset,
            order=order,
        )
        result = []
        for sprint in sprints:
            task_counts = self.store.task_counts(sprint_id=sprint.id)
            entry: dict[str, Any] = {
                "id": sprint.id,
                "project_id": sprint.project_id,
                "title": sprint.title,
                "goal": sprint.goal,
                "status": sprint.status,
                "order_index": sprint.order_index,
                "started_at": sprint.started_at,
                "completed_at": sprint.completed_at,
                "task_counts": {
                    **task_counts,
                    "total": sum(task_counts.values()),
                },
                "ready_to_finish": sprint_ready_to_finish(sprint.status, task_counts),
                "totals": self.store.run_totals(sprint_id=sprint.id),
            }
            if sprint.status == "active":
                entry["tasks"] = [
                    {"id": t.id, "task_key": t.task_key, "title": t.title, "status": t.status, "task_type": t.task_type}
                    for t in self.store.list_tasks(sprint_id=sprint.id)
                ]
            result.append(entry)
        return {"sprints": result, "total": total}

    def get_sprint(self, sprint_id: str) -> dict[str, Any]:
        """Return one sprint summary payload."""

        sprint = self._require_sprint(sprint_id)

        project = self.store.get_project(sprint.project_id)
        counts = self.store.task_counts(sprint_id=sprint.id)
        return {
            "id": sprint.id,
            "project_id": sprint.project_id,
            "title": sprint.title,
            "goal": sprint.goal,
            "status": sprint.status,
            "started_at": sprint.started_at,
            "completed_at": sprint.completed_at,
            # The project's task selection mode: whether the engine picks its
            # own tasks instead of running only what was planned.
            "picks_own_tasks": bool(
                project and resolve_project_settings(project).task_selection_mode == "autonomous"
            ),
            # The tasks Foreman took from the backlog into this sprint on its
            # own, against the limit per sprint (ADR-0028).
            "started_by_foreman": len(pulled_task_ids(self.store, sprint)),
            "foreman_limit": resolve_project_settings(project).max_autonomous_tasks if project else None,
            "task_counts": counts,
            # Every task done or cancelled while the sprint is active: the
            # rule the engine finishes it by (ADR-0037).
            "ready_to_finish": sprint_ready_to_finish(sprint.status, counts),
            "totals": self.store.run_totals(sprint_id=sprint.id),
            "checkpoint": self._checkpoint(sprint),
            # The workflow it runs through, pinned when it was activated, and
            # the step it is at (ADR-0053 decision 1).
            "workflow": sprint_workflow_shown(self.store, sprint, project),
            # A user's block on this sprint, and on the workspace (ADR-0043).
            "block": serialize_level_block(self.store.get_sprint_block(sprint.id)),
            "workspace_block": serialize_level_block(self.store.get_workspace_block()),
            # What its work is doing now, for the status line (ADR-0043).
            "work": sprint_work_status(
                self.store, sprint, workspace_block=self.store.get_workspace_block()
            ),
        }

    def _checkpoint(self, sprint: Sprint) -> dict[str, Any] | None:
        """The tag (and note) of the sprint's last completion, or why there is none (spec 6.4)."""

        if sprint.status != "completed":
            return None
        events = self.store.list_sprint_events(
            sprint.id, event_types=["engine.checkpoint", "engine.checkpoint_failed"]
        )
        for event in reversed(events):
            payload = event.payload
            if payload.get("sprint_id") != sprint.id or not same_instant(payload.get("completed_at"), sprint.completed_at):
                continue
            if event.event_type == "engine.checkpoint_failed":
                return {"tag": None, "sha": None, "note_path": None, "changelog_path": None, "problem": payload.get("reason")}
            return {
                "tag": payload.get("tag"),
                "sha": payload.get("sha"),
                "note_path": payload.get("note_path"),
                "changelog_path": payload.get("changelog_path"),
                "problem": None,
            }
        return None

    def create_sprint(
        self,
        project_id: str,
        *,
        title: str,
        goal: str | None = None,
        initial_tasks: list[dict[str, Any]] | None = None,
        workflow: str | None = None,
    ) -> dict[str, Any]:
        """Create one sprint for a project, optionally with an initial task list and the workflow it names."""

        project = self.store.get_project(project_id)
        if project is None:
            raise NotFoundError(f"Project not found: {project_id}")
        if not title.strip():
            raise InvalidRequestError("Sprint title is required.")


        # The sprint and its first tasks are made whole or not at all: a task
        # refused (a document not on the default branch) leaves nothing made.
        created_tasks = []
        mutations = self._mutations()
        try:
            with self.store.atomic():
                sprint = mutations.create_sprint(project, title=title, goal=goal, workflow=workflow)
                for i, task_data in enumerate(initial_tasks or []):
                    task_title = str(task_data.get("title", "")).strip()
                    if not task_title:
                        continue
                    task_type = str(task_data.get("task_type", "feature"))
                    task = mutations.add_task(
                        sprint,
                        title=task_title,
                        task_type=task_type if task_type in TASK_TYPES else "feature",
                        acceptance_criteria=str(task_data.get("acceptance_criteria") or "") or None,
                        description=str(task_data.get("description") or "") or None,
                        rests_on=task_data.get("rests_on"),
                        order_index=i,
                    )
                    created_tasks.append(
                        {"id": task.id, "task_key": task.task_key, "title": task.title, "task_type": task.task_type}
                    )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc

        return {
            "id": sprint.id,
            "title": sprint.title,
            "goal": sprint.goal,
            "status": sprint.status,
            "order_index": sprint.order_index,
            "created_at": sprint.created_at,
            "tasks_created": len(created_tasks),
        }

    def list_sprint_tasks(self, sprint_id: str) -> dict[str, Any]:
        """Return task cards for one sprint board."""

        task_totals = {
            str(row["task_id"]): row
            for row in self.store.task_run_totals(sprint_id=sprint_id)
        }
        sprint = self.store.get_sprint(sprint_id)
        project = self.store.get_project(sprint.project_id) if sprint else None
        definitions = self._project_definitions(project)
        instances = open_task_instances(self.store, project.id) if project is not None else None
        run_next = (
            self.store.run_requested_task_ids(sprint.project_id) if sprint else set()
        )
        holds = HoldReader(self.store)
        running = (
            {run.task_id: run for run in self.store.list_runs(project_id=sprint.project_id, status="running")}
            if sprint
            else {}
        )
        now_running = self._now_running(running)
        # What a task whose step waits for its resources waits for (ADR-0051 decision 9).
        waiting = resource_waits(self.store, project_id=sprint.project_id) if sprint else {}
        # What an agent's own command waits for while its step runs (ADR-0051 decision 10).
        commands_waiting = (
            resource_waits(self.store, project_id=sprint.project_id, kind=HOLD_KIND_COMMAND) if running else {}
        )
        # The tasks whose next step needs a backend whose usage window is spent.
        spent = (
            {
                step.task.id: {"backend": step.backend, "until": step.wait.until_at}
                for step in describe_engine(self.store, sprint.project_id, now=self._now()).waiting_steps
            }
            if sprint
            else {}
        )
        # Why the engine passed over each task that could start (ADR-0053 decision 6).
        passed_over = start_waits(self.store, sprint.project_id) if sprint else {}
        result = []
        tasks = self.store.list_tasks(sprint_id=sprint_id)
        waits_since = self.store.last_runs_ended(
            [task.id for task in tasks if task.status in ("in_progress", "blocked") and task.id not in running]
        )
        took = self.store.work_of_tasks([task.id for task in tasks if task.status == "done"])
        for task in tasks:
            metrics = task_totals.get(task.id, {})
            gates = self._gate_steps(task, definitions, instances, project)
            result.append(
                {
                    "id": task.id,
                    "project_id": task.project_id,
                    "sprint_id": task.sprint_id,
                    "task_key": task.task_key,
                    "title": task.title,
                    "status": task.status,
                    # A "Run next" the engine has not started yet.
                    "run_next": task.id in run_next,
                    "task_type": task.task_type,
                    "priority": task.priority,
                    "branch_name": task.branch_name,
                    "assigned_role": task.assigned_role,
                    "blocked_reason": task.blocked_reason,
                    "hold": holds.hold(task),
                    "step_running": task.id in running,
                    # The step that runs now: since when, on which worker (none:
                    # on the server) or for which it waits, and the last thing it did.
                    "running": now_running.get(task.id),
                    # Since when a task under way that runs nothing waits.
                    "waits_since": waits_since.get(task.id),
                    # The unfinished tasks it waits for, by key ("Waiting for FOR-65").
                    "waits_for": waits_for(self.store, task),
                    # The resources its step waits for, and who holds them.
                    "waits_for_resources": waiting.get(task.id),
                    # The same of a command its agent runs under a resource.
                    "command_waits_for_resources": commands_waiting.get(task.id),
                    # The backend its next step needs, whose usage window is spent,
                    # and when it is tried again.
                    "waits_for_backend": spent.get(task.id),
                    # Why the engine did not start it, as it recorded it: the
                    # reason, the tasks it waits for and since when.
                    "start_wait": passed_over.get(task.id) if task.status == "todo" else None,
                    # What its block holds: the task (the default) or the project.
                    "block_scope": (
                        task.block.scope
                        if task.status == "blocked" and task.block is not None
                        else ("task" if task.status == "blocked" else None)
                    ),
                    "acceptance_criteria": task.acceptance_criteria,
                    "workflow_current_step": task.workflow_current_step,
                    "step_visit_counts": dict(task.step_visit_counts),
                    "awaiting_human_gate": self._at_human_gate(task, gates),
                    "gate_policy": self._gate_policy(task, gates),
                    # What a row's Approve names: the branch's head or the plan.
                    "gate_version": self._gate_version(task, project, gates),
                    "blocked_kind": blocked_kind(task, self.store),
                    "executor_overrides": task.executor_overrides,
                    "source": task_source(task),
                    "checks": _serialize_task_checks(task.completion_evidence),
                    # How a done task finished, and who: the board and the list say it.
                    "finished": task_finish(self.store, task),
                    # What a done task's steps took, and the lines its branch changed.
                    "took_ms": took[task.id][0] if task.id in took else None,
                    "lines": _lines_changed(task.completion_evidence),
                    "totals": {
                        "total_token_count": metrics.get("total_token_count", 0),
                        "token_usage": metrics.get("token_usage"),
                        "total_cost_usd": metrics.get("total_cost_usd", 0.0),
                        "run_count": metrics.get("run_count", 0),
                    },
                }
            )
        return {"tasks": result}

    def _now_running(self, running: dict[str | None, Run]) -> dict[str | None, dict[str, Any]]:
        """The steps that run, by task id: ``{started_at, worker, worker_seen_at, queued, last}``.

        ``worker_seen_at`` is when the worker it runs on was last heard from.
        ``queued`` is a step sent to a worker that none has taken yet:
        ``{worker, since}``, the one worker that may take it, or None for any.
        """

        if not running:
            return {}
        workers = {worker.id: worker for worker in self.store.list_workers()}
        on = {step.task_id: workers.get(step.worker_id or "") for step in self.store.running_worker_steps()}
        project_ids = {run.project_id for run in running.values()}
        queued = {
            step.task_id: step
            for project_id in project_ids
            for step in self.store.waiting_worker_steps(project_id)
            if step.task_id not in on
        }
        last = self.store.latest_run_events([run.id for run in running.values()], TOLD_EVENTS)
        shown: dict[str | None, dict[str, Any]] = {}
        for task_id, run in running.items():
            event = last.get(run.id)
            worker, sent = on.get(task_id), queued.get(task_id)
            pinned = workers.get(sent.pinned_worker_id or "") if sent is not None else None
            shown[task_id] = {
                "started_at": run.started_at or run.created_at,
                "worker": worker.name if worker is not None else None,
                "worker_seen_at": worker.last_seen_at if worker is not None else None,
                "queued": {"worker": pinned.name if pinned else None, "since": sent.created_at} if sent else None,
                "last": told_event(event) if event else None,
            }
        return shown

    def list_sprint_events(
        self,
        sprint_id: str,
        *,
        limit: int = ACTIVITY_EVENT_LIMIT,
        after_event_id: str | None = None,
        before_event_id: str | None = None,
        event_types: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Return the sprint activity batch payload.

        ``event_types`` keeps only those event types (the sprint page asks for
        ``workflow.step_completed``).

        With no cursor: returns the most recent ``limit`` events.
        With ``after_event_id``: returns events newer than that cursor (SSE).
        With ``before_event_id``: returns events older than that cursor (load-more).
        """

        if after_event_id:
            events = self.store.list_sprint_events(
                sprint_id,
                after_event_id=after_event_id,
                limit=limit,
                event_types=event_types,
            )
        elif before_event_id:
            events = self.store.list_sprint_events(
                sprint_id,
                before_event_id=before_event_id,
                limit=limit,
                event_types=event_types,
            )
        else:
            events = self.store.list_recent_sprint_events(
                sprint_id, limit=limit, event_types=event_types
            )
        return {
            "events": [self._serialize_event(event) for event in events],
            "has_more": len(events) == limit,
        }

    def list_sprint_stream_messages(
        self,
        sprint_id: str,
        *,
        limit: int = STREAM_BATCH_LIMIT,
        after_event_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return the incremental streaming payload batch for one sprint."""

        events = self.list_sprint_events(
            sprint_id,
            limit=limit,
            after_event_id=after_event_id,
        )["events"]
        return [
            {
                "event_id": str(event["id"]),
                "payload": {"type": "event", "event": event},
            }
            for event in events
        ]

    def list_project_stream_messages(
        self,
        project_id: str,
        *,
        limit: int = STREAM_BATCH_LIMIT,
        after_event_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return the next streaming batch for a whole project.

        With a cursor: the events after it, oldest first. Without one: the
        most recent ``limit`` events, so a new listener starts with context.
        A cursor that no longer exists (its event was pruned) starts over
        from the most recent events instead of going silent.
        """

        self._require_project(project_id)
        if after_event_id and self.store.get_event(after_event_id) is not None:
            events = self.store.list_events(
                project_id=project_id, after_event_id=after_event_id, limit=limit
            )
        else:
            events = self.store.list_recent_events(project_id=project_id, limit=limit)
        return [
            {
                "event_id": event.id,
                "payload": {"type": "event", "event": self._serialize_event(event)},
            }
            for event in events
        ]

    def transition_sprint(
        self,
        sprint_id: str,
        *,
        target_status: str,
        pass_over: Sequence[str] = (),
        note: str | None = None,
    ) -> dict[str, Any]:
        """Transition one sprint to a new lifecycle status.

        Completing it may pass over checks whose last result is a failure, by
        their steps' names (``pass_over``), with a ``note`` saying why.
        """

        sprint = self.store.get_sprint(sprint_id)
        if sprint is None:
            raise NotFoundError(f"Sprint not found: {sprint_id}")
        try:
            sprint = self._mutations().transition_sprint(
                sprint, target_status, pass_over=tuple(pass_over), note=note
            )
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {
            "id": sprint.id,
            "status": sprint.status,
            "started_at": sprint.started_at,
            "completed_at": sprint.completed_at,
        }

    def send_back_sprint(self, sprint_id: str, *, note: str | None = None) -> dict[str, Any]:
        """Send an active sprint back from the gate it waits at, to where its workflow routes it."""

        sprint = self._require_sprint(sprint_id)
        try:
            self._mutations().send_back_sprint(sprint, note=note)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"id": sprint.id, "status": sprint.status, "workflow": sprint_workflow_shown(self.store, sprint)}

    def update_sprint_fields(self, sprint_id: str, *, updates: dict[str, Any]) -> dict[str, Any]:
        """Apply non-lifecycle field updates to one sprint (title, goal)."""

        sprint = self._require_sprint(sprint_id)
        try:
            sprint = self._mutations().edit_sprint(sprint, updates)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {
            "id": sprint.id,
            "title": sprint.title,
            "goal": sprint.goal,
            "status": sprint.status,
        }

    def move_sprint(self, sprint_id: str, *, direction: str) -> dict[str, Any]:
        """Move a planned sprint one place up or down the queue; return the planned order."""

        sprint = self._require_sprint(sprint_id)
        try:
            sprint = self._mutations().move_sprint(sprint, direction)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        planned = [
            entry.id for entry in self.store.list_sprints(sprint.project_id) if entry.status == "planned"
        ]
        return {"id": sprint.id, "order_index": sprint.order_index, "planned_order": planned}

    def delete_sprint(self, sprint_id: str) -> dict[str, Any]:
        """Delete a sprint and its tasks; refused when one of them has run or merged."""

        sprint = self.store.get_sprint(sprint_id)
        if sprint is None:
            raise NotFoundError(f"Sprint not found: {sprint_id}")
        project_id = sprint.project_id
        try:
            removal = self._mutations().delete_sprint(sprint)
        except MutationError as exc:
            raise InvalidRequestError(str(exc)) from exc
        payload: dict[str, Any] = {"ok": "deleted", "sprint_id": sprint_id, "project_id": project_id}
        if removal.warnings:
            payload["warning"] = removal.warning
            payload["warnings"] = list(removal.warnings)
        return payload
