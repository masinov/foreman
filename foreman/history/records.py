"""Writing what the engine did: runs, events and attention turns.

``RunRecords`` is the engine's only writer of runs and events. An event
belongs to a run of a task, to a sprint, or to the project (ADR-0037).
Every event it saves is offered to the notifier, and a run that ends
blocked raises one attention turn.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any
from uuid import uuid4

from ..domain.facts import Fact
from ..domain.models import Event, Project, Run, Sprint, Task, TokenUsage, utc_now_text
from ..notifications.delivery import NotificationDispatcher
from ..notifications.policy import resolve_notification_policy
from ..store import ForemanStore
from .logs import compact_payload, event_log_level, get_logger, log_event

_LOGGER = get_logger("orchestrator")

#: The role an engine record is written under, as its made-up runs were.
ENGINE_ROLE = "_builtin:orchestrator"


def new_id(prefix: str) -> str:
    """Return a new identifier with a readable prefix."""

    return f"{prefix}-{uuid4().hex[:12]}"


class RunRecords:
    """Creates and completes runs and emits their events for one store."""

    def __init__(self, store: ForemanStore, notifier: NotificationDispatcher) -> None:
        self.store = store
        self.notifier = notifier

    def session_id_from_events(self, run: Run) -> str | None:
        """Return the backend session id announced during ``run``, if any.

        Runners emit ``agent.session`` as soon as the backend reports its
        session (Claude Code's ``init`` line); completion payloads repeat it,
        but a run that is killed or interrupted never reaches completion.
        """

        for event in reversed(self.store.list_events(run_id=run.id)):
            if event.event_type == "agent.session":
                session_id = str(event.payload.get("session_id") or "").strip()
                if session_id:
                    return session_id
        return None

    def create_running_run(
        self,
        task: Task,
        *,
        role_id: str,
        workflow_step: str,
        agent_backend: str,
        model: str | None = None,
        branch_name: str | None = None,
        prompt_text: str | None = None,
        role_digest: str | None = None,
    ) -> Run:
        """Open a step's run; ``role_digest`` is the version of its role's definition (ADR-0053)."""

        now = utc_now_text()
        run = Run(
            id=new_id("run"),
            task_id=task.id,
            project_id=task.project_id,
            role_id=role_id,
            workflow_step=workflow_step,
            agent_backend=agent_backend,
            status="running",
            model=model,
            branch_name=branch_name,
            prompt_text=prompt_text,
            role_digest=role_digest,
            started_at=now,
            created_at=now,
        )
        self.store.save_run(run)
        # The resources the step holds name its run (ADR-0051 decision 9).
        self.store.note_run_on_resource_leases(task.id, run.id)
        return run

    def create_system_run(
        self,
        task: Task,
        *,
        workflow_step: str,
        outcome: str,
        detail: str,
        role_id: str = "_builtin:orchestrator",
        agent_backend: str = "orchestrator",
        attention_trigger: str | None = None,
    ) -> Run:
        now = utc_now_text()
        run = Run(
            id=new_id("run"),
            task_id=task.id,
            project_id=task.project_id,
            role_id=role_id,
            workflow_step=workflow_step,
            agent_backend=agent_backend,
            status="completed",
            outcome=outcome,
            outcome_detail=detail,
            started_at=now,
            completed_at=now,
            created_at=now,
        )
        self.store.save_run(run)
        # A blocked system run means the task is transitioning to blocked: raise
        # exactly one attention-needed signal so a manager/human can intervene.
        if outcome == "blocked":
            self.emit_attention_needed(
                run, task.id, attention_trigger or "task_blocked", reason=detail
            )
        return run

    def emit_attention_needed(
        self,
        run: Run,
        task_id: str | None,
        trigger: str,
        *,
        reason: str | None = None,
    ) -> Event | None:
        """Emit one ``engine.attention_needed`` event for a supervision turn.

        One per run: a run ends in at most one block, and several paths may
        see the same block (a built-in step that blocked the task, then the
        workflow finding no transition for its outcome; a blocker signal,
        then the step's end). The first raises the turn; a later one for the
        same run adds nothing, so a person is told once (FOR-230). Returns
        the event raised, or None when the run had raised one already.

        ``reason`` is why the task waits, carried on the event: the task row
        may not hold it yet when the event is written, and the notice reads
        the event.
        """

        if self.store.has_event(
            task_id=run.task_id, event_type="engine.attention_needed", run_id=run.id
        ):
            return None
        project = self.store.get_project(run.project_id)
        task = self.store.get_task(task_id) if task_id else None
        payload: dict[str, Any] = {
            "trigger": trigger,
            "task_id": task_id,
            # What the project asked to be told about, persisted so a
            # later policy change cannot rewrite this moment.
            "notify": self.notification_policy(project, task),
        }
        if reason and reason.strip():
            payload["reason"] = reason.strip()
        return self.emit_event(run, "engine.attention_needed", payload)

    def notification_policy(self, project: Project | None, task: Task | None) -> str:
        """Resolve the notification decision for the events worth announcing."""

        return resolve_notification_policy(project, task)

    def attention_trigger_for_block(self, task: Task) -> str:
        """Pick the supervision trigger for a freshly-blocked task.

        A block driven by a failed completion-evidence proof gate is surfaced as
        ``evidence_failed`` so the digest leads with the proof verdict; any other
        block is the generic ``task_blocked``.
        """
        evidence = task.completion_evidence
        if evidence is not None and getattr(evidence, "proof_status", None) == "failed":
            return "evidence_failed"
        return "task_blocked"

    def complete_run(
        self,
        run: Run,
        *,
        status: str,
        outcome: str,
        detail: str,
        model: str | None = None,
        session_id: str | None = None,
        cost_usd: float | None = None,
        token_count: int | None = None,
        token_usage: TokenUsage | None = None,
        duration_ms: int | None = None,
        retry_count: int | None = None,
        failure_type: str | None = None,
        commit_sha: str | None = None,
        session_cost_usd: float | None = None,
        record: dict[str, Any] | None = None,
        verdict_refused: bool = False,
        facts: Callable[[Run], Sequence[Fact]] | None = None,
    ) -> None:
        """Complete ``run`` with how it ended.

        ``facts`` gives the facts the completed run's record holds (a
        developer's report): written in the transaction that saves the run.
        """

        run.status = status
        run.outcome = outcome
        run.outcome_detail = detail
        if failure_type is not None:
            run.failure_type = failure_type
        run.model = model
        run.session_id = session_id
        if cost_usd is not None:
            run.cost_usd = cost_usd
        if token_count is not None:
            run.token_count = token_count
        if token_usage is not None:
            run.token_usage = token_usage
        if retry_count is not None:
            run.retry_count = retry_count
        if commit_sha is not None:
            run.commit_sha = commit_sha
        if session_cost_usd is not None:
            run.session_cost_usd = session_cost_usd
        if record is not None:
            run.record = record
        run.verdict_refused = verdict_refused
        run.duration_ms = duration_ms
        run.completed_at = utc_now_text()
        # A worker claim may have updated the run's kept prompt text on the
        # server when adding machine notes; preserve what is stored rather
        # than clobbering it with the pre-claim in-memory copy.
        stored = self.store.get_run(run.id)
        if stored is not None:
            run.prompt_text = stored.prompt_text
            run.fallback_text = stored.fallback_text
        if facts is None:
            self.store.save_run(run)
        else:
            self.store.save_run_with_facts(run, facts(run))

    def emit_event(
        self,
        run: Run,
        event_type: str,
        payload: dict[str, Any],
        *,
        role_id: str | None = None,
        timestamp: str | None = None,
        facts: Callable[[Event], Sequence[Fact]] | None = None,
    ) -> Event:
        """Record one event of a run of a task.

        ``facts`` gives the facts the event is the record of: written in the
        transaction that saves it (ADR-0053 decision 3), so neither is kept
        without the other.
        """

        event = self.run_event(run, event_type, payload, role_id=role_id, timestamp=timestamp)
        if facts is None:
            return self._keep(event, step=run.workflow_step)
        self.store.save_event_with_facts(event, facts(event))
        return self.announce(event, step=run.workflow_step)

    def emit_events(
        self,
        run: Run,
        events: Sequence[tuple[str, dict[str, Any]]],
        *,
        facts: Callable[[Event], Sequence[Fact]] | None = None,
    ) -> None:
        """Record several events of a run, each a type and a payload, in one transaction: all or none.

        ``facts`` is as for :meth:`emit_event`. They are announced once all are saved.
        """

        if not events:
            return
        saved: list[Event] = []
        with self.store.atomic():
            for event_type, payload in events:
                event = self.run_event(run, event_type, payload)
                if facts is None:
                    self.store.save_event(event)
                else:
                    self.store.save_event_with_facts(event, facts(event))
                saved.append(event)
        for event in saved:
            self.announce(event, step=run.workflow_step)

    def run_event(
        self,
        run: Run,
        event_type: str,
        payload: dict[str, Any],
        *,
        role_id: str | None = None,
        timestamp: str | None = None,
    ) -> Event:
        """An event of a run of a task, not yet saved.

        For an event that must be written in the transaction of the change
        it records (a finding, a collecting: ADR-0045 section 2, rule 4): the
        caller saves it inside that transaction, then hands it to
        ``announce`` once it has committed.
        """

        return Event(
            id=new_id("event"),
            run_id=run.id,
            task_id=run.task_id,
            project_id=run.project_id,
            event_type=event_type,
            timestamp=timestamp or utc_now_text(),
            role_id=role_id or run.role_id,
            payload=payload,
            # A run of a sprint's instance has no task: its events name the instance.
            instance_id=run.instance_id if run.task_id is None else None,
        )

    def emit_sprint_event(
        self,
        sprint: Sprint,
        event_type: str,
        payload: dict[str, Any],
        *,
        facts: Sequence[Fact] = (),
    ) -> Event:
        """Record one event of a sprint: it started, finished, is ready to finish, was tagged.

        ``facts`` are the facts the event is the record of (the close's tag
        and commit): written in the transaction that saves it.
        """

        event = Event(
            id=new_id("event"),
            run_id=None,
            task_id=None,
            sprint_id=sprint.id,
            project_id=sprint.project_id,
            event_type=event_type,
            role_id=ENGINE_ROLE,
            payload=payload,
        )
        if not facts:
            return self._keep(event)
        self.store.save_event_with_facts(event, facts)
        return self.announce(event)

    def emit_project_event(
        self, project_id: str, event_type: str, payload: dict[str, Any]
    ) -> Event:
        """Record one event of the project: a command naming no task, a pruning."""

        event = Event(
            id=new_id("event"),
            run_id=None,
            task_id=None,
            project_id=project_id,
            event_type=event_type,
            role_id=ENGINE_ROLE,
            payload=payload,
        )
        return self._keep(event)

    def emit_sprint_attention(self, sprint: Sprint, trigger: str) -> Event:
        """Raise one attention turn about a sprint (``sprint_resolved``)."""

        project = self.store.get_project(sprint.project_id)
        return self.emit_sprint_event(
            sprint,
            "engine.attention_needed",
            {
                "trigger": trigger,
                "task_id": None,
                "sprint_id": sprint.id,
                "notify": self.notification_policy(project, None),
            },
        )

    def _keep(self, event: Event, *, step: str | None = None) -> Event:
        """Save an event, write it to the process log and offer it to the notifier."""

        self.store.save_event(event)
        return self.announce(event, step=step)

    def announce(self, event: Event, *, step: str | None = None) -> Event:
        """Write a saved event to the process log and offer it to the notifier.

        Outside any transaction: what is logged and notified is what was
        committed.
        """

        # Mirror every persisted event to the process log so `foreman serve`,
        # which has no terminal, can be understood from its log alone. The
        # level comes from the event family: the narrative at INFO, the agent
        # output firehose at DEBUG, so a resident engine's own lifecycle stays
        # readable. The logger is inert until the CLI configures a handler.
        log_event(
            _LOGGER,
            event.event_type,
            level=event_log_level(event.event_type),
            project_id=event.project_id,
            task_id=event.task_id,
            run_id=event.run_id,
            sprint_id=event.sprint_id,
            step=step,
            role_id=event.role_id,
            # Nested rather than flattened: event payloads carry their own
            # ``task_id``/``run_id`` keys whose meaning differs from the row's.
            payload=compact_payload(event.payload),
        )
        # Notification is a read of the persisted event, not a second source of
        # truth: whatever the audit log says happened is what a destination is
        # told. The dispatcher queues and returns; it never sends here, and it
        # never raises, so no notification setup can fail a run.
        self.notifier.consider(event)
        return event
