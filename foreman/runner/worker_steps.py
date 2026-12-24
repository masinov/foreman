"""Running a step on a worker, as the engine sees it (ADR-0047 section 4).

``WorkerStepRunner`` is an ``AgentRunner``: the engine starts it as it starts
Claude Code or Codex, and reads the same events from it. Instead of starting
a harness it puts the step in the database for a worker to take, and yields
the events the worker sends as they arrive. While it waits it yields
``agent.tick``, so the engine keeps its task's lease and hears a person's
Stop. A worker that stops renewing loses the step, and the step ends with an
error that says so: a lost worker is shown to a person, never retried in
silence. A step the server ended because it refused the worker's events ends
with that reason, and is not sent again: the same events would be refused.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from ..domain.gateway import without_model_keys
from ..domain.people import instant_of, instant_text
from ..domain.workers import EVENTS_REFUSED, WorkerStep
from ..store import ForemanStore
from . import wire
from .base import AgentEvent, AgentRunConfig, InfrastructureError

#: How often the database is read for the step's new events.
POLL_SECONDS = 0.5
#: How often the engine is ticked while nothing arrives.
TICK_SECONDS = 10.0
#: How long a step waits for a worker before the wait is said in the activity.
SAY_WAITING_AFTER_SECONDS = 15.0


class WorkerLostError(InfrastructureError):
    """A worker stopped answering while it ran a step: its lease ran out.

    The link dropped or the machine went away. Nothing says the step's work
    was wrong, so the step is sent to a worker again.
    """


class WorkerStepRunner:
    """Sends one task's or sprint's steps to a worker and yields what comes back."""

    def __init__(
        self,
        store: ForemanStore,
        *,
        project_id: str,
        task_id: str | None = None,
        instance_id: str | None = None,
        labels: Sequence[str] = (),
        repository: Mapping[str, Any] | None = None,
        notes_handover: Mapping[str, Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
        poll_seconds: float = POLL_SECONDS,
        tick_seconds: float = TICK_SECONDS,
        raise_when_lost: bool = False,
    ) -> None:
        if task_id is None and instance_id is None:
            raise ValueError("WorkerStepRunner requires a task_id or an instance_id.")
        self.store = store
        self.project_id = project_id
        self.task_id = task_id
        self.instance_id = instance_id
        self.labels = list(labels)
        #: The commit the step works on, for a worker with a disk of its own
        #: (``repo.transport.repository_of``; ADR-0047 section 6).
        self.repository = dict(repository) if repository is not None else None
        #: Server-only metadata for late-binding machine notes on claim
        #: (``engine/step_notes.py``); stripped before returning config to the worker.
        self.notes_handover = dict(notes_handover) if notes_handover is not None else None
        self._sleep = sleep
        self._monotonic = monotonic
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.poll_seconds = poll_seconds
        self.tick_seconds = tick_seconds
        #: A worker that stops answering raises ``WorkerLostError`` instead of
        #: ending the step with an error, so ``run_with_retry`` sends the step
        #: to a worker again and the agent carries on in its session.
        self.raise_when_lost = raise_when_lost

    def run(self, config: AgentRunConfig) -> Iterator[AgentEvent]:
        if self.task_id is not None:
            # A step that holds a worker's resource runs on that worker
            # (ADR-0051 decision 9). Otherwise a task stays on its
            # worker: its session and its worktree are there.
            pinned_worker_id = (
                self.store.worker_held_by_task(self.task_id)
                or self.store.last_worker_of_task(self.task_id)
            )
        else:
            assert self.instance_id is not None
            # A sprint's step has no task session or branch worktree: it pins
            # only to the worker whose resource it holds, if any.
            pinned_worker_id = self.store.worker_held_by_instance(self.instance_id)
        step = self.store.queue_worker_step(
            WorkerStep(
                id=f"wstep-{uuid4().hex[:16]}",
                project_id=self.project_id,
                task_id=self.task_id,
                instance_id=self.instance_id,
                backend=config.backend,
                config=_for_a_worker(config, self.repository, self.notes_handover),
                labels=self.labels,
                pinned_worker_id=pinned_worker_id,
                created_at=instant_text(self._now()),
            )
        )
        try:
            yield from self._follow(step)
        finally:
            # Also when the engine stops reading (a person's Stop, a
            # shutdown): the worker is told at its next renewal.
            self.store.close_worker_step(step.id, instant_text(self._now()))

    def _follow(self, step: WorkerStep) -> Iterator[AgentEvent]:
        seen = 0
        queued_at = last_tick = self._monotonic()
        said_waiting = said_acquired = False
        while True:
            current = self.store.get_worker_step(step.id)
            if current is None:
                yield _error("The step sent to a worker is gone from the database.")
                return
            events = self.store.worker_step_events_after(step.id, seen)
            if current.state != "queued" and not said_acquired:
                said_acquired = True
                yield AgentEvent("agent.worker_acquired", {"worker": self._worker_name(current)})
            for event in events:
                seen = event.seq
                yield AgentEvent(event.event_type, event.payload, event.timestamp)
            if current.state == "finished":
                if seen < current.last_event_seq:
                    continue
                wire.raise_failure(current.result)
                if current.result.get("outcome") == wire.CANCELLED:
                    detail = str(current.result.get("detail") or "").strip()
                    yield _error(
                        "The worker stopped the step" + (f": {detail}" if detail else "."),
                        worker_lost=True,
                    )
                return
            if current.state == "lost" and current.result.get(EVENTS_REFUSED):
                yield _error(
                    f"The server refused the events the worker {self._worker_name(current)} sent "
                    f"for this step, and ended it: {current.result[EVENTS_REFUSED]} It is not sent "
                    "to a worker again by itself, because the same events would be refused again.",
                    events_refused=True,
                )
                return
            if current.state in ("lost", "cancelled"):
                yield _error(
                    f"The worker {self._worker_name(current)} was revoked or the step was "
                    "cancelled while it ran.",
                    worker_lost=True,
                )
                return
            if (
                current.state == "running"
                and current.lease_expires_at
                and instant_of(current.lease_expires_at) < self._now()
            ):
                name = self._worker_name(current)
                self.store.lose_worker_step(
                    step.id, fencing=current.fencing, at=instant_text(self._now())
                )
                lost = (
                    f"The worker {name} stopped answering while it ran this step. "
                    "The step is lost; what it had committed is on the task's branch."
                    if self.task_id is not None
                    else f"The worker {name} stopped answering while it ran this step. The step is lost."
                )
                if self.raise_when_lost:
                    raise WorkerLostError(lost)
                yield _error(lost, worker_lost=True, lease_expired=True)
                return
            if events:
                continue
            moment = self._monotonic()
            if (
                current.state == "queued"
                and not said_waiting
                and moment - queued_at >= SAY_WAITING_AFTER_SECONDS
            ):
                said_waiting = True
                yield AgentEvent(
                    "agent.worker_waiting",
                    {
                        "labels": list(current.labels),
                        "worker": self._worker_name(current, pinned=True),
                    },
                )
            if moment - last_tick >= self.tick_seconds:
                last_tick = moment
                yield AgentEvent("agent.tick")
            self._sleep(self.poll_seconds)

    def _worker_name(self, step: WorkerStep, *, pinned: bool = False) -> str | None:
        worker_id = step.pinned_worker_id if pinned else step.worker_id
        worker = self.store.get_worker(worker_id) if worker_id else None
        return worker.name if worker is not None else None


def _for_a_worker(
    config: AgentRunConfig,
    repository: Mapping[str, Any] | None = None,
    notes_handover: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What a worker is sent: the step as the harness takes it, with no model key.

    A role's ``[agent.env]`` may name the server's key for a model. It stays
    here (ADR-0047 section 7): the worker's harness reaches the model through
    the server's gateway, or with the machine's own sign-in.

    ``repository`` goes with it: what a worker with a disk of its own needs
    to work on the same commit (section 6). ``notes_handover`` stays on the
    server (stripped at ``POST /worker/steps/{step_id}/acquire``) to late-bind machine notes.
    """

    data = wire.config_to_wire(config)
    data["env"] = without_model_keys(data["env"])
    if repository is not None:
        data["repository"] = dict(repository)
    if notes_handover is not None:
        data["_notes_handover"] = dict(notes_handover)
    return data


def _error(message: str, **flags: bool) -> AgentEvent:
    return AgentEvent("agent.error", {"error": message, **flags})
