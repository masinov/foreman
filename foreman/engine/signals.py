"""Acting on what an agent reports while it works.

Agents emit ``FOREMAN_SIGNAL`` lines: the task they chose, a task they want
created, progress, a blocker. ``SignalHandler`` persists every agent event
and applies the signals a role is allowed to send.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping

from ..domain.blocks import Block
from ..domain.errors import FencedWriteError
from ..domain.models import TASK_TYPES, Event, Project, Run, Task
from ..mutations import Mutations, MutationError
from ..mutations.base import FilingRefused
from ..mutations.findings import ReportedFinding
from ..repo.git import GitError, head_sha
from ..definitions.roles import RoleDefinition
from ..store import ForemanStore
from .coerce import optional_string
from .limits import resolve_project_settings
from .leasing import TaskLeases
from ..history.records import RunRecords
from .results import AgentEventRecord
from .task_writes import TaskWrites


_LOGGER = logging.getLogger(__name__)

#: The fields of a finding signal that make it the same signal.
_FINDING_FIELDS: tuple[str, ...] = ("title", "severity", "detail", "evidence", "path")

#: The fields of a task_created signal that make it the same signal.
_TASK_FIELDS: tuple[str, ...] = ("title", "task_type", "description", "criteria")

#: ``max_filings_per_task`` when the project's settings do not validate:
#: a limit still holds.
_DEFAULT_FILING_LIMIT = 10


class SignalHandler:
    """Persists agent events and applies their signals for one store."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        roles: Mapping[str, RoleDefinition],
        records: RunRecords,
        leases: TaskLeases,
        tasks: TaskWrites,
    ) -> None:
        self.store = store
        self.roles = roles
        self.records = records
        self.leases = leases
        self.tasks = tasks

    def emit_agent_events(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        events: tuple[AgentEventRecord, ...],
    ) -> None:
        for event_record in events:
            self.records.emit_event(
                run,
                event_record.event_type,
                event_record.payload,
                role_id=role_id,
                timestamp=event_record.timestamp,
            )
            self.apply(run, task, project, role_id, event_record)

    def persist_agent_event(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        event_record: AgentEventRecord,
    ) -> None:
        """Persist one agent event immediately while a native step is active."""

        self.records.emit_event(
            run,
            event_record.event_type,
            event_record.payload,
            role_id=role_id,
            timestamp=event_record.timestamp,
        )
        self.apply(run, task, project, role_id, event_record)

    def apply(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        event_record: AgentEventRecord,
    ) -> None:
        payload = event_record.payload
        if event_record.event_type.startswith("signal.") and event_record.event_type not in {
            "signal.invalid",
            "signal.unknown",
            "signal.rejected",
        }:
            signal_name = event_record.event_type.removeprefix("signal.")
            role = self.roles.get(role_id)
            if role is not None and signal_name not in role.signals:
                self.records.emit_event(
                    run,
                    "signal.rejected",
                    {
                        "signal": signal_name,
                        "role_id": role_id,
                        "reason": f"Role {role_id!r} may not emit {signal_name}.",
                    },
                    role_id=role_id,
                )
                return
        if event_record.event_type == "signal.task_created":
            # Follow-up work an agent finds goes to the backlog, filed under
            # the project's triage policy like any other filed work. It never
            # joins the sprint the agent is running in (ADR-0021).
            task_type = optional_string(payload.get("task_type")) or "feature"
            if task_type not in TASK_TYPES:
                self.records.emit_event(
                    run,
                    "signal.rejected",
                    {
                        "signal": "task_created",
                        "role_id": role_id,
                        "field": "task_type",
                        "reason": (
                            f"{task_type!r} is not a task type "
                            f"(expected one of: {', '.join(TASK_TYPES)}); filed as a feature."
                        ),
                    },
                    role_id=role_id,
                )
                task_type = "feature"
            digest = _signal_digest(task, run, role_id, payload, _TASK_FIELDS)
            try:
                filed, earlier = Mutations(
                    self.store,
                    via="engine",
                    actor=f"agent:{role_id}",
                    role=role_id,
                    on_behalf_of=task.responsible_id,
                ).file_task_by_signal(
                    project,
                    task,
                    signal_digest=digest,
                    limit=self._filing_limit(project),
                    title=optional_string(payload.get("title")) or "(agent-created task)",
                    task_type=task_type,
                    description=optional_string(payload.get("description")),
                    acceptance_criteria=optional_string(payload.get("criteria")),
                    created_by=f"agent:{role_id}",
                    event_payload={"filed_from_task_id": task.id, "filed_from_run_id": run.id},
                )
            except FilingRefused as exc:
                self._reject_filing(run, task, project, role_id, "task_created", digest, str(exc))
                return
            except MutationError as exc:
                self._reject_filing(run, task, project, role_id, "task_created", None, str(exc))
                return
            if filed is None:
                return  # this signal was applied before: it files nothing new
            self.records.emit_event(
                run,
                "engine.task_created",
                {
                    "task_id": filed.task.id,
                    "task_key": filed.task.task_key,
                    "title": filed.task.title,
                    "task_type": filed.task.task_type,
                    "created_by": filed.task.created_by,
                    "sprint_id": filed.task.sprint_id,
                    "status": filed.task.status,
                },
            )
            return

        if event_record.event_type == "signal.finding":
            self._report_finding(run, task, project, role_id, payload)
            return

        if event_record.event_type == "signal.blocker":
            message = optional_string(payload.get("message"))
            if message:
                task.status = "blocked"
                task.blocked_reason = message
                task.block = Block(kind="agent_blocker", step=task.workflow_current_step)
                self.tasks.save(task)
                self.leases.release(task, project)
                self.records.emit_attention_needed(
                    run, task.id, "task_blocked", reason=message
                )

    def _report_finding(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        payload: Mapping[str, object],
    ) -> None:
        """Record a defect an agent found outside its task's change (ADR-0045 section 2).

        It goes through the report mutation, so an exact repeat is a
        sighting, with the task, the run and the branch head it was found at.
        The same signal seen again for the task's step (a resumed stream, a
        retried step) lands on nothing new. A report the mutation refuses is
        recorded as ``signal.rejected``; the step carries on either way.
        """

        def activity(reported: ReportedFinding) -> Event | None:
            finding = reported.finding
            return self.records.run_event(
                run,
                "engine.finding_sighted" if reported.sighting else "engine.finding_reported",
                {
                    "finding_id": finding.id,
                    "finding_key": finding.finding_key,
                    "title": finding.title,
                    "severity": finding.severity,
                    "path": finding.path,
                    **(
                        {"came_back": reported.came_back.finding_key}
                        if reported.came_back is not None
                        else {}
                    ),
                },
            )

        digest = _signal_digest(task, run, role_id, payload, _FINDING_FIELDS)
        try:
            reported = Mutations(
                self.store,
                via="engine",
                actor=f"agent:{role_id}",
                role=role_id,
                on_behalf_of=task.responsible_id,
            ).report_finding(
                project,
                title=str(payload.get("title") or ""),
                severity=str(payload.get("severity") or ""),
                detail=optional_string(payload.get("detail")),
                evidence=optional_string(payload.get("evidence")),
                path=optional_string(payload.get("path")),
                source="agent",
                reported_by=f"agent:{role_id}",
                found_task=task if task.task_key else None,
                found_run_id=run.id,
                found_commit=self._branch_head(project, task),
                signal_digest=digest,
                filing_limit=self._filing_limit(project),
                # Its Activity line is written in the finding's transaction
                # (ADR-0045 section 2, rule 4): a kill keeps both or neither.
                activity=activity,
            )
        except FilingRefused as exc:
            self._reject_filing(run, task, project, role_id, "finding", digest, str(exc))
            return
        except MutationError as exc:
            self._reject_finding(run, role_id, str(exc))
            return
        except FencedWriteError:
            raise  # the task is another engine's now: the step stops, nothing is recorded
        except Exception as exc:  # noqa: BLE001 - a finding never stops the step
            _LOGGER.exception("Could not record a finding of run %s", run.id)
            self._reject_finding(run, role_id, f"Could not be recorded: {exc}")
            return
        if reported.activity is not None:
            try:
                self.records.announce(reported.activity, step=run.workflow_step)
            except Exception:  # noqa: BLE001 - the line is saved; only its log or notice is lost
                _LOGGER.exception("Could not announce event %s", reported.activity.id)

    def _reject_finding(self, run: Run, role_id: str, reason: str) -> None:
        self.records.emit_event(
            run,
            "signal.rejected",
            {"signal": "finding", "role_id": role_id, "reason": reason},
            role_id=role_id,
        )

    def _reject_filing(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        signal: str,
        digest: str | None,
        reason: str,
    ) -> None:
        """Record a refused filing, once: the same signal sent again is not recorded again."""

        try:
            if digest and self.store.signal_refusal_recorded(project.id, task.id, digest):
                return
        except Exception:  # noqa: BLE001 - a doubt about a replay is not a reason to lose the line
            _LOGGER.exception("Could not look for an earlier refusal of run %s", run.id)
        self.records.emit_event(
            run,
            "signal.rejected",
            {
                "signal": signal,
                "role_id": role_id,
                "reason": reason,
                **({"digest": digest} if digest else {}),
            },
            role_id=role_id,
        )

    @staticmethod
    def _filing_limit(project: Project) -> int:
        try:
            return resolve_project_settings(project).max_filings_per_task
        except Exception:  # noqa: BLE001 - unusable settings never lift the limit
            return _DEFAULT_FILING_LIMIT

    @staticmethod
    def _branch_head(project: Project, task: Task) -> str | None:
        if not task.branch_name:
            return None
        try:
            return head_sha(project.repo_path, f"refs/heads/{task.branch_name}")
        except (GitError, OSError):
            return None


def _signal_digest(
    task: Task,
    run: Run,
    role_id: str,
    payload: Mapping[str, object],
    fields: tuple[str, ...],
) -> str:
    """What makes an agent's signal the same signal: its task, step, role and content."""

    content = {
        "task": task.task_key or task.id,
        "step": run.workflow_step,
        "role": role_id,
        **{name: payload.get(name) for name in fields},
    }
    text = json.dumps(content, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
