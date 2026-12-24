"""Workers: the programs that run steps for the server (ADR-0047 section 4).

The engine stays on the server. A step that runs an agent is sent to a
worker: a program on a machine that connects out to the server, takes the
step under a lease, runs the harness there and sends back what it does. This
module names what the two sides share: a worker, a step sent to one, an event
of it, and the three secrets (the one-time enrol token, the worker's own
credential, and the credential of one step).
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from collections.abc import Mapping

from .errors import ForemanError
from .given import REPORTED_PART_EVENT, UnaccountedText, reported_part
from .models import utc_now_text

#: The one-time token an administrator hands to a new worker.
ENROL_TOKEN_PREFIX = "fme_"
#: A worker's own credential: it polls and takes steps with it.
WORKER_CREDENTIAL_PREFIX = "fmw_"
#: The credential of one step, bound to its worker and its lease.
STEP_TOKEN_PREFIX = "fms_"

#: How long an enrol token can be exchanged.
ENROL_LIFETIME = timedelta(hours=1)
#: How long a worker holds a step without renewing before it counts as lost.
STEP_LEASE_SECONDS = 180.0
#: How often a worker renews its step.
STEP_RENEW_SECONDS = 15.0
#: The longest the server holds a worker's poll open.
POLL_SECONDS = 50.0
#: How often a worker's last-seen time is written while it calls: a call
#: within this long of the last one written changes nothing.
WORKER_SEEN_EVERY = timedelta(seconds=10)
#: The most events one batch carries.
MAX_EVENTS_PER_BATCH = 500
#: What a worker's stream may carry (FOR-298): what its agent did
#: (``agent.*``, as the runner reads the harness), what the agent signalled
#: (``signal.*``) and what a command it ran printed (``command.*``). Nothing
#: else: not the engine's types (``engine.*``, FOR-F121), nor a workflow's,
#: a gate's or a task's, which would read as something the engine ran or saw.
WORKER_EVENT_PREFIXES: tuple[str, ...] = ("agent.", "signal.", "command.")
#: The ``agent.*`` types the server says itself about a step on a worker, and
#: a worker may not: the text it handed over (``agent.prompt``), its retry
#: loop's failed attempt and which text the next is sent
#: (``agent.infra_error``'s ``next_sends``, ``runner/base.run_with_retry``),
#: and the worker that took the step, the wait for one, the heartbeat
#: (``runner/worker_steps.py``).
SERVER_AGENT_EVENTS: frozenset[str] = frozenset(
    {"agent.prompt", "agent.infra_error", "agent.worker_acquired", "agent.worker_waiting", "agent.tick"}
)

def refused_worker_event(event_type: str, payload: Mapping[str, Any]) -> str | None:
    """Why a worker's stream may not carry this event, or None when it may.

    The one check of what a worker reports (``mutations/workers.record_step_events``):
    its type is one of :data:`WORKER_EVENT_PREFIXES` and not one of
    :data:`SERVER_AGENT_EVENTS`, and a part it says it added
    (``agent.given_part``) is a message after the text, by itself
    (``domain/given.reported_part``).
    """

    if not event_type.startswith(WORKER_EVENT_PREFIXES):
        return (
            f"A worker may not post an event of the type {event_type!r}: its stream carries "
            f"{', '.join(prefix + '*' for prefix in WORKER_EVENT_PREFIXES)} only."
        )
    if event_type in SERVER_AGENT_EVENTS:
        return f"A worker may not post {event_type!r}: the server says it of the step itself."
    if event_type == REPORTED_PART_EVENT:
        try:
            reported_part(payload)
        except UnaccountedText as exc:
            return str(exc)
    return None


#: In the ``result`` of a step the server ended (state ``lost``) because it
#: refused a batch of its events: the reason. Only the server writes a lost
#: step's result, so a worker cannot say it (FOR-F180).
EVENTS_REFUSED = "events_refused"

STEP_STATES: tuple[str, ...] = ("queued", "running", "finished", "lost", "cancelled")

_SECRET_BYTES = 32
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_LABEL = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,62}$")


class WorkerError(ForemanError):
    """A worker's name or labels are not valid. The message says why."""


@dataclass(slots=True)
class Worker:
    """A program enrolled to run steps. Its secrets are never in this record."""

    id: str
    name: str
    #: What the machine offers (an operating system, installed software).
    labels: list[str] = field(default_factory=list)
    #: The projects it may serve; empty means every project.
    project_ids: list[str] = field(default_factory=list)
    enrol_hash: str | None = None
    enrol_expires_at: str | None = None
    credential_hash: str | None = None
    created_by: str = ""
    created_at: str = field(default_factory=utc_now_text)
    enrolled_at: str | None = None
    last_seen_at: str | None = None
    revoked_at: str | None = None
    #: What the worker last said of updating itself (``--self-update``): its
    #: outcome, message, the commits and when; empty when it never did.
    self_update: dict[str, Any] = field(default_factory=dict)

    @property
    def is_enrolled(self) -> bool:
        return self.credential_hash is not None

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def may_serve(self, project_id: str, labels: list[str] | tuple[str, ...]) -> bool:
        """Whether a step of this project that asks for ``labels`` can go to it."""

        if self.project_ids and project_id not in self.project_ids:
            return False
        return set(labels) <= set(self.labels)


@dataclass(slots=True)
class WorkerStep:
    """One step sent to a worker: what to run, who took it, and how it ended."""

    id: str
    project_id: str
    #: The task it is a step of; None for a step of a sprint's workflow
    #: instance (``instance_id``).
    task_id: str | None
    backend: str
    #: What the worker is started with (``runner.wire``); emptied when the step ends.
    config: dict[str, Any] = field(default_factory=dict)
    #: Labels a worker must have to take it.
    labels: list[str] = field(default_factory=list)
    #: The only worker that may take it: the one the task's earlier steps ran
    #: on, where its session and worktree are.
    pinned_worker_id: str | None = None
    state: str = "queued"
    worker_id: str | None = None
    #: Raised each time the step is taken or declared lost; a call that
    #: carries an older number is refused.
    fencing: int = 0
    step_token_hash: str | None = None
    #: The hash of the credential its agent reaches the model gateway with
    #: (ADR-0047 section 7), while it runs.
    gateway_token_hash: str | None = None
    lease_expires_at: str | None = None
    last_event_seq: int = 0
    result: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_text)
    acquired_at: str | None = None
    finished_at: str | None = None
    #: The workflow instance the step belongs to: its task's (filled in by
    #: the store), or a sprint's when it has no task.
    instance_id: str | None = None


@dataclass(slots=True)
class WorkerStepEvent:
    """One event of a step, numbered by its worker from 1."""

    seq: int
    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=utc_now_text)


def mint_enrol_token() -> str:
    return ENROL_TOKEN_PREFIX + secrets.token_urlsafe(_SECRET_BYTES)


def mint_worker_credential() -> str:
    return WORKER_CREDENTIAL_PREFIX + secrets.token_urlsafe(_SECRET_BYTES)


def mint_step_token() -> str:
    return STEP_TOKEN_PREFIX + secrets.token_urlsafe(_SECRET_BYTES)


def looks_like_worker_secret(presented: str | None) -> bool:
    """Whether a presented credential is one of a worker's three."""

    return bool(presented) and presented.strip().startswith(
        (ENROL_TOKEN_PREFIX, WORKER_CREDENTIAL_PREFIX, STEP_TOKEN_PREFIX)
    )


def clean_worker_name(name: str) -> str:
    cleaned = (name or "").strip().lower()
    if not _NAME.match(cleaned):
        raise WorkerError(
            "A worker's name is 1 to 63 characters: lower-case letters, digits, "
            "`.`, `_` and `-`, starting with a letter or a digit."
        )
    return cleaned


def clean_worker_labels(labels: object) -> list[str]:
    """Labels as they are stored: lower case, each once, sorted."""

    if labels is None:
        return []
    if isinstance(labels, str) or not isinstance(labels, (list, tuple, set, frozenset)):
        raise WorkerError("Labels are a list of words.")
    cleaned: set[str] = set()
    for label in labels:
        text = str(label).strip().lower()
        if not _LABEL.match(text):
            raise WorkerError(
                f"{label!r} is not a label: 1 to 63 lower-case letters, digits, "
                "`.`, `_`, `:` and `-`, starting with a letter or a digit."
            )
        cleaned.add(text)
    return sorted(cleaned)
