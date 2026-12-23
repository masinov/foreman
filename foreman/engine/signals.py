"""Acting on what an agent reports while it works.

Agents emit ``FOREMAN_SIGNAL`` lines: the task they chose, a task they want
created, progress, a blocker, a resource they made. ``SignalHandler`` persists every agent event
and applies the signals a role is allowed to send.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, replace

from ..domain.blocks import Block
from ..domain.errors import FencedWriteError
from ..domain.findings import Finding
from ..domain.models import TASK_TYPES, Event, Project, Run, Task
from ..domain.resources import ResourceError, ResourceReport, clean_report
from ..domain.notes import ABOUT_BACKEND, ABOUT_PROJECT, ABOUT_WORKER, NoteError, split_about
from ..mutations import Mutations, MutationError
from ..mutations.base import FilingRefused
from ..mutations.findings import ReportedFinding
from ..mutations.resources import report_resource
from ..repo.git import GitError, head_sha
from ..definitions.roles import BACKENDS, RoleDefinition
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

#: The fields of a note signal that make it the same signal.
_NOTE_FIELDS: tuple[str, ...] = ("text", "about", "until")

#: The fields of a finding signal that make the note it carries the same note.
_FINDING_NOTE_FIELDS: tuple[str, ...] = (*_FINDING_FIELDS, "note")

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
        for event_record in map(_checked, events):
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

        event_record = _checked(event_record)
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
            carries_note = payload.get("note") is not None
            if carries_note and not self._may_write_note(run, project, role_id, "finding"):
                return  # refused whole: no finding is written without its note
            reported = self._report_finding(run, task, project, role_id, payload)
            if carries_note and reported is not None:
                self._write_note(run, task, project, role_id, payload, finding=reported.finding)
            return

        if event_record.event_type == "signal.resource":
            self._report_resource(run, task, project, role_id, payload)
            return

        if event_record.event_type == "signal.note":
            if self._may_write_note(run, project, role_id, "note"):
                self._write_note(run, task, project, role_id, payload)
            return

        if event_record.event_type == "signal.note_wrong":
            if self._may_write_note(run, project, role_id, "note_wrong"):
                self._report_note_wrong(run, task, project, role_id, payload)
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
    ) -> ReportedFinding | None:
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
            return None
        except MutationError as exc:
            self._reject_finding(run, role_id, str(exc))
            return None
        except FencedWriteError:
            raise  # the task is another engine's now: the step stops, nothing is recorded
        except Exception as exc:  # noqa: BLE001 - a finding never stops the step
            _LOGGER.exception("Could not record a finding of run %s", run.id)
            self._reject_finding(run, role_id, f"Could not be recorded: {exc}")
            return None
        if reported.activity is not None:
            try:
                self.records.announce(reported.activity, step=run.workflow_step)
            except Exception:  # noqa: BLE001 - the line is saved; only its log or notice is lost
                _LOGGER.exception("Could not announce event %s", reported.activity.id)
        return reported

    def _report_resource(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        payload: Mapping[str, object],
    ) -> None:
        """Record a resource an agent made outside its working copy (ADR agents-report-resources).

        It waits for an owner to confirm it and stops nothing: a report that
        cannot be recorded is ``signal.rejected`` with the reason, and the
        step carries on.
        """

        digest: str | None = None
        try:
            report = clean_report(payload)
            digest = _report_digest(task, report)
            resource = report_resource(
                self.store,
                project,
                task,
                report,
                reported_by=f"agent:{role_id}",
                digest=digest,
                limit=self._filing_limit(project),
            )
        except (ResourceError, MutationError) as exc:
            self._reject_filing(run, task, project, role_id, "resource", digest, str(exc))
            return
        except FencedWriteError:
            raise  # the task is another engine's now: the step stops, nothing is recorded
        except Exception as exc:  # noqa: BLE001 - a report never stops the step
            _LOGGER.exception("Could not record a resource of run %s", run.id)
            self._reject_filing(
                run, task, project, role_id, "resource", None,
                f"Could not be recorded ({type(exc).__name__}).",
            )  # fmt: skip
            return
        if resource is None:
            return  # this report was recorded before: it changes nothing
        self.records.emit_event(
            run,
            "engine.resource_reported",
            {"resource_id": resource.id, "name": resource.name, "where": resource.location},
        )

    # ── notes (ADR-0053 decision 7) ──────────────────────────────────────

    def _may_write_note(self, run: Run, project: Project, role_id: str, signal: str) -> bool:
        """Whether a signal of notes is applied: refused, as a malformed one is, where notes are off.

        A finding that carries a note needs the role to be one that may send
        ``note`` too. A refusal is recorded and nothing is written.
        """

        try:
            notes_on = resolve_project_settings(project).notes
        except Exception:  # noqa: BLE001 - unusable settings never turn notes on
            notes_on = False
        if not notes_on:
            reason = "notes are off in this project (the `notes` setting); nothing was written"
            if signal == "finding":
                reason = (
                    "the finding carries a note, and notes are off in this project (the "
                    "`notes` setting); nothing was written: send the finding without its note"
                )
            self.records.emit_event(
                run,
                "signal.invalid",
                {"signal": signal, "reason": reason},
                role_id=role_id,
            )
            return False
        role = self.roles.get(role_id)
        if signal == "finding" and role is not None and "note" not in role.signals:
            self.records.emit_event(
                run,
                "signal.rejected",
                {
                    "signal": "finding",
                    "role_id": role_id,
                    "reason": f"Role {role_id!r} may not emit note; the finding carries one.",
                },
                role_id=role_id,
            )
            return False
        return True

    def _write_note(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        payload: Mapping[str, object],
        *,
        finding: Finding | None = None,
    ) -> None:
        """Record an agent's note, ``reported``; a finding's is about the project and tied to it."""

        if finding is not None:
            text = optional_string(payload.get("note"))
            about: tuple[str, str | None] | None = (ABOUT_PROJECT, None)
            until = None
            digest = _signal_digest(task, run, role_id, payload, _FINDING_NOTE_FIELDS)
            signal = "finding"
        else:
            text = optional_string(payload.get("text"))
            about = None
            until = optional_string(payload.get("until"))
            digest = _signal_digest(task, run, role_id, payload, _NOTE_FIELDS)
            signal = "note"
        try:
            if about is None:
                about = self._note_subject(run, task, project, optional_string(payload.get("about")))
            note, earlier = Mutations(
                self.store,
                via="engine",
                actor=f"agent:{role_id}",
                role=role_id,
                on_behalf_of=task.responsible_id,
            ).write_note_by_signal(
                project,
                task,
                run=run,
                role_id=role_id,
                text=text or "",
                about_kind=about[0],
                about_id=about[1],
                until=until,
                finding=finding,
                signal_digest=digest,
                limit=self._filing_limit(project),
            )
        except FilingRefused as exc:
            self._reject_filing(run, task, project, role_id, signal, digest, str(exc))
            return
        except MutationError as exc:
            self._reject_filing(run, task, project, role_id, signal, None, str(exc))
            return
        if earlier:
            return  # this signal was applied before: it writes nothing new
        self.records.emit_event(
            run,
            "engine.note_written",
            {
                "note_id": note.id,
                "note_key": note.note_key,
                "about_kind": note.about_kind,
                "about_id": note.about_id,
                "state": note.state,
                **({"finding_key": finding.finding_key} if finding is not None else {}),
            },
        )

    def _note_subject(
        self, run: Run, task: Task, project: Project, about: str | None
    ) -> tuple[str, str | None]:
        """What an agent's note is about, as recorded: the worker, backend or resource it names.

        ``worker`` is the worker the step runs on, ``backend`` the run's
        backend; ``resource:<name>`` is the project's resource of that name,
        else the server's the project names, else the step's worker's.
        """

        try:
            kind, name = split_about(about)
        except NoteError as exc:
            raise MutationError(f"Refused: {exc}") from exc
        if kind == ABOUT_PROJECT:
            return kind, None
        if kind == ABOUT_BACKEND:
            backend = name or run.agent_backend
            if backend not in BACKENDS:
                raise MutationError(
                    f"Refused: {backend!r} is not a backend (expected one of: {', '.join(BACKENDS)})."
                )
            return kind, backend
        running_on = self.store.running_worker_of_task(task.id) if task.id else None
        if kind == ABOUT_WORKER:
            if name:
                worker = self.store.get_worker_by_name(name.lower())
                if worker is None or worker.is_revoked:
                    raise MutationError(f"Refused: there is no worker named {name}.")
                return kind, worker.id
            if running_on is None:
                raise MutationError(
                    "Refused: this step runs on no worker, so a note about its worker names none."
                )
            return kind, running_on
        if not name:
            raise MutationError("Refused: a note about a resource names it: resource:<name>.")
        cleaned = name.lower()
        resource = self.store.find_resource(cleaned, project_id=project.id) or next(
            (r for r in self.store.server_resources_of_project(project.id) if r.name == cleaned),
            None,
        )
        if resource is None and running_on is not None:
            resource = self.store.find_resource(cleaned, worker_id=running_on)
        if resource is None:
            raise MutationError(f"Refused: there is no resource named {cleaned} for this step.")
        return kind, resource.id

    def _report_note_wrong(
        self,
        run: Run,
        task: Task,
        project: Project,
        role_id: str,
        payload: Mapping[str, object],
    ) -> None:
        """A note an agent says is wrong: hidden from steps, and listed for a person."""

        try:
            note, earlier = Mutations(
                self.store,
                via="engine",
                actor=f"agent:{role_id}",
                role=role_id,
                on_behalf_of=task.responsible_id,
            ).report_note_wrong(
                project,
                task,
                run=run,
                role_id=role_id,
                note_ref=optional_string(payload.get("note")) or "",
                reason=optional_string(payload.get("reason")) or "",
            )
        except MutationError as exc:
            self.records.emit_event(
                run,
                "signal.rejected",
                {"signal": "note_wrong", "role_id": role_id, "reason": str(exc)},
                role_id=role_id,
            )
            return
        if earlier:
            return
        self.records.emit_event(
            run,
            "engine.note_reported_wrong",
            {"note_id": note.id, "note_key": note.note_key, "reason": note.wrong_reason},
        )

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


def _checked(event_record: AgentEventRecord) -> AgentEventRecord:
    """An agent's event as it may be kept: a resource's report that is refused leaves only why.

    The runner checks a report where it reads it; a worker's is checked again
    here, so that nothing it sends puts a secret in the record.
    """

    if event_record.event_type != "signal.resource":
        return event_record
    try:
        report = clean_report(event_record.payload)
    except ResourceError as exc:
        return replace(
            event_record,
            event_type="signal.invalid",
            payload={"signal": "resource", "reason": str(exc)},
        )
    return replace(
        event_record,
        payload={
            "name": report.name,
            "where": report.location,
            "remove_how": report.remove_how,
            **({"secret_ref": report.secret_ref} if report.secret_ref else {}),
        },
    )


def _report_digest(task: Task, report: ResourceReport) -> str:
    """What makes a report of a resource the same report: its task and what it says, whichever step sent it."""

    text = json.dumps({"task": task.task_key or task.id, "resource": asdict(report)}, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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
