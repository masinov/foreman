"""The terminal's reports: the workspace status, a board, a task's history, a run's transcript, cost.

The CLI prints these as text or, with ``--json``, as the dict itself, so the
two never disagree (ADR-0032). Reads the API already serves (a project, a
sprint and its tasks) are taken from those services rather than read again.
"""

from __future__ import annotations

from ..definitions.sprint_workflow import sprint_workflow_shown

from dataclasses import asdict
from typing import Any

from ..history.blocks import blocked_kind, blocked_kind_counts
from ..history.day_spending import spent_today
from ..history.worktree_kept import kept_worktree_of
from ..definitions.task_workflow import describe_task_workflow
from ..definitions.workflows import text_conditional_routes
from ..domain.given import STEP_SENT, given_by_run
from ..domain.models import Event, Project, Run, Sprint, Task
from ..definitions.usable import project_unusable
from ..domain.settings import places_in_force, settings_of
from ..domain.timeline import RunOnRecord, build_timeline
from ..domain.rests_on import DocumentRef, RestsOnError, parse_entry
from ..engine.control import describe_engine
from ..store import ForemanStore, redacted_address
from .actors import PeopleShown
from .base import Service
from .errors import InvalidRequestError, NotFoundError
from .findings import findings_of_tasks
from .sprints import SprintService
from .task_finish import task_finish
from .views import dependencies_of, serialize_backend_waits, serialize_unusable, task_filed_from
from .resources import resource_waits, resources_made_by_task

#: The migration since which a visit's number is its own (``tasks.step_visit_numbers``).
VISITS_NUMBERED_AT = 70


def _names(ref: DocumentRef, wanted: DocumentRef) -> bool:
    """Whether a task's document is the wanted one: the path, and the heading when one is asked for."""

    return ref.path == wanted.path and (not wanted.heading or ref.heading == wanted.heading)


def _rests_on(task: Task, wanted: DocumentRef) -> bool:
    return any(_names(ref, wanted) for ref in task.rests_on)


def run_payload(run: Run) -> dict[str, Any]:
    """One run, every field, as plain values."""

    payload = asdict(run)
    payload["token_usage"] = run.token_usage.as_dict()
    return payload


def event_payload(event: Event) -> dict[str, Any]:
    """One event, every field, as plain values."""

    return {
        "id": event.id,
        "run_id": event.run_id,
        "task_id": event.task_id,
        "sprint_id": event.sprint_id,
        "instance_id": event.instance_id,
        "project_id": event.project_id,
        "event_type": event.event_type,
        "timestamp": event.timestamp,
        "role_id": event.role_id,
        "payload": event.payload,
    }


def event_from_payload(payload: dict[str, Any]) -> Event:
    """The event a payload of ``event_payload`` describes."""

    return Event(**payload)


def places_of(project: Project) -> dict[str, int]:
    """A project's places: what it asks for, the server's ceiling, and the number in force."""

    settings = settings_of(project)
    return {
        "parallel_tasks": settings.parallel_tasks,
        "max_parallel_tasks": settings.max_parallel_tasks,
        "in_force": places_in_force(settings),
    }


def running_tasks(store: ForemanStore, sprint: Sprint) -> list[dict[str, Any]]:
    """Every task of the sprint with a step running now, in the order its step started."""

    tasks = {task.id: task for task in store.list_tasks(sprint_id=sprint.id)}
    started: dict[str, Any] = {}
    for run in store.list_runs(project_id=sprint.project_id, status="running"):
        if run.task_id in tasks and run.task_id not in started:
            started[run.task_id] = run
    ordered = sorted(started.values(), key=lambda run: run.started_at or "")
    return [
        {
            "task_id": run.task_id,
            "task_key": tasks[run.task_id].task_key,
            "title": tasks[run.task_id].title,
            "step": run.workflow_step,
            "started_at": run.started_at,
        }
        for run in ordered
    ]


class ReportService(Service):
    """What `foreman status`, `board`, `history`, `transcript` and `cost` show."""

    def projects(self) -> dict[str, Any]:
        """Every project with its active sprint and where its tasks stand."""

        rows = []
        for project in self._visible_projects():
            active = self.store.get_active_sprint(project.id)
            rows.append(
                {
                    "id": project.id,
                    "name": project.name,
                    "repo_path": project.repo_path,
                    "workflow_id": project.workflow_id,
                    "default_branch": project.default_branch,
                    "active_sprint_id": active.id if active else None,
                    "active_sprint_title": active.title if active else None,
                    "task_counts": self.store.task_counts(project.id),
                }
            )
        return {"database": redacted_address(str(self.store.db_path)), "projects": rows}

    def project(self, project_id: str) -> dict[str, Any]:
        """One project: where it lives, its sprints, its tasks, its runs, its settings."""

        project = self._require_project(project_id)
        active = self.store.get_active_sprint(project.id)
        return {
            "database": redacted_address(str(self.store.db_path)),
            "id": project.id,
            "name": project.name,
            "repo_path": project.repo_path,
            "spec_path": project.spec_path,
            "workflow_id": project.workflow_id,
            "methodology": project.methodology,
            "default_branch": project.default_branch,
            "active_sprint": {"id": active.id, "title": active.title} if active else None,
            "sprint_count": len(self.store.list_sprints(project.id)),
            "task_counts": self.store.task_counts(project_id=project.id),
            "totals": self.store.run_totals(project_id=project.id),
            "settings": dict(project.settings or {}),
        }

    def sprints(self, project_id: str) -> dict[str, Any]:
        """A project's sprints in order, each with its task counts and run totals."""

        project = self._require_project(project_id)
        return {
            "database": redacted_address(str(self.store.db_path)),
            "project_id": project.id,
            "project_name": project.name,
            "sprints": [
                {
                    "id": sprint.id,
                    "title": sprint.title,
                    "goal": sprint.goal,
                    "status": sprint.status,
                    "order_index": sprint.order_index,
                    "started_at": sprint.started_at,
                    "completed_at": sprint.completed_at,
                    "task_counts": self.store.task_counts(sprint_id=sprint.id),
                    "run_totals": self.store.run_totals(project_id=project.id, sprint_id=sprint.id),
                    # The workflow it runs through and the step it is at (ADR-0053 decision 1).
                    "workflow": sprint_workflow_shown(self.store, sprint, project),
                }
                for sprint in self.store.list_sprints(project.id)
            ],
        }

    def tasks(
        self, project_id: str, *, sprint_id: str | None = None, rests_on: str | None = None
    ) -> dict[str, Any]:
        """A project's tasks, sprint by sprint, each with its run totals.

        With ``rests_on`` (``path`` or ``path#heading``), only the tasks that
        name that document, whatever their status and wherever they are:
        finished ones and the backlog's (filed, accepted, declined) included.
        """

        project = self._require_project(project_id)
        sprints = self.store.list_sprints(project.id)
        if sprint_id:
            sprints = [sprint for sprint in sprints if sprint.id == sprint_id]
        elif rests_on:
            backlog = self.store.get_backlog(project.id)
            if backlog is not None:
                sprints.append(backlog)
        sprint_ids = {sprint.id for sprint in sprints}
        tasks = [
            task for task in self.store.list_tasks(project_id=project.id) if task.sprint_id in sprint_ids
        ]
        try:
            wanted = parse_entry(rests_on) if rests_on else None
        except RestsOnError as exc:
            raise InvalidRequestError(str(exc)) from exc
        if wanted is not None:
            tasks = [task for task in tasks if _rests_on(task, wanted)]
        totals = {
            str(row["task_id"]): row for row in self.store.task_run_totals(project_id=project.id)
        }
        order = {sprint.id: index for index, sprint in enumerate(sprints)}
        tasks.sort(key=lambda task: order[task.sprint_id])
        return {
            "database": redacted_address(str(self.store.db_path)),
            "project_id": project.id,
            "project_name": project.name,
            "sprints": [
                {"id": sprint.id, "title": sprint.title, "status": sprint.status, "kind": sprint.kind}
                for sprint in sprints
            ],
            "tasks": [
                {
                    "id": task.id,
                    "key": task.task_key,
                    "sprint_id": task.sprint_id,
                    "title": task.title,
                    "task_type": task.task_type,
                    "status": task.status,
                    "blocked_reason": task.blocked_reason,
                    "branch_name": task.branch_name,
                    "workflow_current_step": task.workflow_current_step,
                    "rests_on": [ref.as_dict() for ref in task.rests_on if wanted is None or _names(ref, wanted)],
                    "runs": totals.get(task.id, {}).get("run_count", 0),
                    "tokens": totals.get(task.id, {}).get("total_token_count", 0),
                    "cost_usd": float(totals.get(task.id, {}).get("total_cost_usd", 0.0)),
                }
                for task in tasks
            ],
        }

    def engine(self, project_id: str, *, command_limit: int) -> dict[str, Any]:
        """The project's engine: who holds it, its heartbeat, its task in hand, recent orders."""

        project = self._require_project(project_id)
        # Whether the work may go on is the holds' to say (ADR-0043); this is
        # the program that runs it: who holds the project, and its heartbeat.
        engine = describe_engine(self.store, project.id, command_limit=command_limit)
        lock = engine.lock
        now = self._now()
        running = self.store.list_tasks(project_id=project.id, statuses=("in_progress",))
        return {
            "database": redacted_address(str(self.store.db_path)),
            "project_id": project.id,
            "project_name": project.name,
            "state": engine.state,
            "resident": lock is not None,
            "holder_id": lock.holder_id if lock is not None else None,
            "heartbeat_at": lock.heartbeat_at if lock is not None else None,
            "heartbeat_age_seconds": lock.heartbeat_age_seconds(now) if lock is not None else None,
            "acquired_at": lock.acquired_at if lock is not None else None,
            "lease_expires_at": lock.expires_at if lock is not None else None,
            "lease_expired": lock.is_expired(now) if lock is not None else False,
            "running_tasks": [{"id": task.id, "title": task.title} for task in running],
            "backend_waits": serialize_backend_waits(engine),
            # The stored roles and workflows that keep it from running anything.
            "unusable_definitions": serialize_unusable(project_unusable(self.store, project)),
            # What was spent, when the day's limit of its manager in charge keeps steps from starting.
            "day_limit": spent_today(self.store, project.id, now=now),
            "commands": [
                {
                    "id": command.id,
                    "command": command.command,
                    "task_id": command.task_id,
                    "status": command.status,
                    "requested_by": command.requested_by,
                    "requested_at": command.requested_at,
                    "result_detail": command.result_detail,
                    "backend": command.backend,
                }
                for command in engine.commands
            ],
        }

    def status(self) -> dict[str, Any]:
        """Every project at once: how many, how many sprints run, where tasks stand."""

        # Blocked splits by workflow, so the kinds are counted per project
        # and summed: "12 blocked" is not actionable, "10 waiting on me, 2
        # dead letters" is.
        projects = self._visible_projects()
        blocked = {"gate": 0, "engine": 0}
        for project in projects:
            counts = blocked_kind_counts(
                self.store.list_tasks(project_id=project.id, status="blocked"), self.store
            )
            for kind, value in counts.items():
                # A question waits for a person, as a gate does.
                blocked["engine" if kind == "engine" else "gate"] += value
        if self.person is None or self.person.is_administrator:
            project_count = self.store.count_projects()
            active_sprints = self.store.count_active_sprints()
            task_counts = self.store.task_counts()
        else:
            project_count = len(projects)
            active_sprints = sum(
                1 for project in projects if self.store.get_active_sprint(project.id) is not None
            )
            task_counts = {
                status: 0 for status in ("triage", "todo", "in_progress", "blocked", "done", "cancelled")
            }
            for project in projects:
                for status, count in self.store.task_counts(project_id=project.id).items():
                    task_counts[status] = task_counts.get(status, 0) + count
        return {
            "database": redacted_address(str(self.store.db_path)),
            "projects": project_count,
            "active_sprints": active_sprints,
            "task_counts": task_counts,
            "blocked": blocked,
        }

    def board(self, project_id: str) -> dict[str, Any]:
        """The project's active sprint and its tasks, or no sprint."""

        project = self._require_project(project_id)
        active = self.store.get_active_sprint(project.id)
        payload: dict[str, Any] = {
            "database": redacted_address(str(self.store.db_path)),
            "project": {"id": project.id, "name": project.name},
            "sprint": None,
            "tasks": [],
            # How many of its tasks run at once (ADR-0051 decision 1).
            "places": places_of(project),
            "running": [],
        }
        if active is None:
            return payload
        sprints = SprintService(self.store, now_factory=self._now)
        payload["sprint"] = sprints.get_sprint(active.id)
        payload["tasks"] = sprints.list_sprint_tasks(active.id)["tasks"]
        payload["running"] = running_tasks(self.store, active)
        return payload

    def history(self, task_id: str) -> dict[str, Any]:
        """One task with every run and event it has (`foreman history`, `task show`)."""

        task = self._require_task(task_id)
        project = self.store.get_project(task.project_id)
        sprint = self.store.get_sprint(task.sprint_id) if task.sprint_id else None
        kind = blocked_kind(task, self.store) if project else None
        facts = self.store.facts(task.id)
        given = given_by_run(facts)
        sent = given_by_run(facts, name=STEP_SENT)
        return {
            "database": redacted_address(str(self.store.db_path)),
            "task": {
                "id": task.id,
                "task_key": task.task_key,
                "title": task.title,
                "status": task.status,
                "task_type": task.task_type,
                "created_by": task.created_by,
                "responsible": PeopleShown(self.store).of(task.responsible_id),
                "branch_name": task.branch_name,
                "worktree_path": task.worktree_path,
                # A finished task's copy that was not removed, and the work on no branch it holds.
                "worktree_kept": kept_worktree_of(self.store, task),
                "assigned_role": task.assigned_role,
                "blocked_reason": task.blocked_reason,
                "blocked_kind": kind,
                # Its block's record: the kind, the step, what carrying on needs.
                "block": task.block.as_dict() if kind is not None and task.block is not None else None,
                "question": self._pending_question(task),
                # The workflow it runs through: the one it started with, its
                # digest, and whether the project's has changed since (ADR-0053).
                "workflow": describe_task_workflow(self.store, task).as_dict(),
                "workflow_current_step": task.workflow_current_step,
                # How a done task finished: merged, merged by hand, ended
                # without a merge (its workflow has none) or closed by hand.
                "finished": task_finish(self.store, task),
                "executor_overrides": task.executor_overrides,
                "step_visit_counts": dict(task.step_visit_counts),
                # What it waits for: a todo task starts only once each is done.
                "dependencies": dependencies_of(self.store, task),
                # The resources its step waits for, and who holds them (ADR-0051).
                "waits_for_resources": resource_waits(
                    self.store, project_id=task.project_id
                ).get(task.id),
                # The resources it made that are still recorded (FOR-366).
                "resources_made": resources_made_by_task(self.store, task),
            },
            "filed_from": task_filed_from(
                self.store, self.store.list_events(task_id=task.id)
            ),
            # The findings accepted into it (ADR-0045), each with its state.
            "findings": findings_of_tasks(self.store, [task]).get(task.id, []),
            "project": {"id": task.project_id, "name": project.name if project else None},
            "sprint": {"id": task.sprint_id, "title": sprint.title if sprint else None},
            "totals": self.store.run_totals(task_id=task.id),
            # Prompts are long; `transcript` shows a run's. What each was
            # given is its parts' digests, from the ledger (ADR-0053 decision 3).
            "runs": [
                {
                    **run_payload(run),
                    "prompt_text": None,
                    "fallback_text": None,
                    "given": given.get(run.id),
                    "sent": sent.get(run.id),
                }
                for run in self.store.list_runs(task_id=task.id)
            ],
            "events": [event_payload(e) for e in self.store.list_events(task_id=task.id)],
        }

    def timeline(self, task_id: str) -> dict[str, Any]:
        """A task's visits, moves and facts, the engine's beside the agent's (`foreman task timeline`).

        Read from the ledger (``transitions``, ``facts``, the revoked
        overrides) and the task's workflow instance, so a task whose runs and
        events were pruned has its whole timeline; beside them, the task's
        runs still on record: when each started (a visit starts at its
        earliest record) and what of it is still kept, to mark the detail
        that is gone; and when migration 70 was applied, before which two
        visits could share a number (``domain/timeline.py``).
        """

        task = self._require_task(task_id)
        transitions = self.store.transitions(task.id)
        facts = self.store.facts(task.id)
        instance = self.store.workflow_instance("task", task.id)
        run_ids = [move.run_id for move in transitions if move.run_id] + [
            fact.run_id for fact in facts if fact.run_id
        ]
        runs = [RunOnRecord.of(row) for row in self.store.runs_on_record(task.id, run_ids)]
        step = task.workflow_current_step
        number = task.visit_number(step)
        is_open = task.status not in ("done", "cancelled") and step is not None and number is not None
        return {
            "database": redacted_address(str(self.store.db_path)),
            **build_timeline(
                task={
                    "id": task.id,
                    "project_id": task.project_id,
                    "task_key": task.task_key,
                    "title": task.title,
                    "status": task.status,
                    "workflow_current_step": step,
                    "open_visit": [step, number] if is_open else None,
                },
                instance=instance.as_dict() if instance is not None else None,
                transitions=transitions,
                facts=facts,
                revoked=self.store.revoked_overrides(task.id),
                runs=runs,
                # Since migration 70 no two visits of a step share a number
                # (FOR-F120); a row written before it may.
                numbered_since=self.store.migration_applied_at(VISITS_NUMBERED_AT),
                routes=text_conditional_routes(instance.definition_text) if instance is not None else (),
                decisions=self.store.list_task_mandate_decisions(task.id),
            ),
        }

    def transcript(self, run_id: str) -> dict[str, Any]:
        """One run, its prompt, and every event it recorded."""

        run = self.store.get_run(run_id)
        if run is None:
            raise NotFoundError(f"Unknown run: {run_id}")
        task = self.store.get_task(run.task_id)
        project = self.store.get_project(run.project_id)
        return {
            "database": redacted_address(str(self.store.db_path)),
            "run": run_payload(run),
            "task": {"id": run.task_id, "title": task.title if task else None},
            "project": {"id": run.project_id, "name": project.name if project else None},
            "events": [event_payload(e) for e in self.store.list_events(run_id=run.id)],
        }

    def cost(self, project_id: str, *, sprint_id: str | None = None) -> dict[str, Any]:
        """What the project's runs, or one sprint's, cost in total and per task."""

        project = self._require_project(project_id)
        sprint = None
        if sprint_id:
            sprint = self.store.get_sprint(sprint_id)
            if sprint is None:
                raise NotFoundError(f"Unknown sprint: {sprint_id}")
            if sprint.project_id != project.id:
                raise NotFoundError(f"Sprint {sprint.id} does not belong to project {project.id}.")
        return {
            "database": redacted_address(str(self.store.db_path)),
            "project": {"id": project.id, "name": project.name},
            "sprint": {"id": sprint.id, "title": sprint.title} if sprint else None,
            "totals": self.store.run_totals(
                project_id=project.id, sprint_id=sprint.id if sprint else None
            ),
            "tasks": self.store.task_run_totals(
                sprint_id=sprint.id if sprint else None,
                project_id=None if sprint else project.id,
            ),
        }
