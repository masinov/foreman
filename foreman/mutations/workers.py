"""Workers and the protocol they speak (ADR-0047 section 4).

An administrator adds a worker and hands it a one-time token; the worker
exchanges it for its own credential. From then on it polls for a step its
labels match, takes it under a lease with a fencing number, renews the lease,
sends the step's events in numbered batches, and finishes it. A worker is the
server's, not a project's, so these are functions of the store like
``mutations.people``, not operations of ``Mutations``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from ..domain.findings import one_line
from ..domain.gateway import GATEWAY_TOKEN_PREFIX, ModelUsage, mint_gateway_token
from ..domain.people import hash_secret, instant_of, instant_text
from ..domain.resources import Resource
from ..domain.workers import (
    ENROL_LIFETIME,
    ENROL_TOKEN_PREFIX,
    EVENTS_REFUSED,
    refused_worker_event,
    MAX_EVENTS_PER_BATCH,
    STEP_LEASE_SECONDS,
    STEP_TOKEN_PREFIX,
    WORKER_CREDENTIAL_PREFIX,
    WORKER_SEEN_EVERY,
    Worker,
    WorkerError,
    WorkerStep,
    WorkerStepEvent,
    clean_worker_labels,
    clean_worker_name,
    mint_enrol_token,
    mint_step_token,
    mint_worker_credential,
)
from ..store import INTEGRITY_ERRORS, ForemanStore
from ..domain.settings import SettingsError, settings_of
from .base import MutationError
from .resources import check_worker_resources, set_worker_resources

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class WorkerRefused(MutationError):
    """A worker's call is refused: its step is not its own any more, or never was."""


@dataclass(frozen=True)
class AddedWorker:
    worker: Worker
    #: Shown once; the worker exchanges it for its credential.
    enrol_token: str
    #: Its machine's resources, as given with it (ADR-0051 decision 9).
    resources: tuple[Resource, ...] = ()


@dataclass(frozen=True)
class EnrolledWorker:
    worker: Worker
    #: Shown once, to the worker.
    credential: str


@dataclass(frozen=True)
class AcquiredStep:
    step: WorkerStep
    #: The credential of this step alone.
    step_token: str
    #: What the step's agent reaches the model gateway with (ADR-0047
    #: section 7). It opens the gateway and nothing else: the agent can read
    #: its own environment, and must not find there what ends its step.
    gateway_token: str = ""
    #: How long it may go unrenewed.
    lease_seconds: float = STEP_LEASE_SECONDS


def add_worker(
    store: ForemanStore,
    *,
    name: str,
    labels: Sequence[str] = (),
    project_ids: Sequence[str] = (),
    resources: Sequence[tuple[str, int]] = (),
    actor: str = "",
    now: Clock = _utc_now,
) -> AddedWorker:
    """Make a worker and the one-time token it enrols with.

    ``resources`` are its machine's, each a name and how many may hold it
    at once (``--resource name=N``, ADR-0051 decision 9); they are checked
    before the worker is made, so a refused one adds nothing.
    """

    try:
        cleaned_name = clean_worker_name(name)
        cleaned_labels = clean_worker_labels(list(labels))
    except WorkerError as exc:
        raise MutationError(str(exc)) from exc
    wanted = check_worker_resources(store, resources)
    projects: list[str] = []
    for project_id in project_ids:
        if store.get_project(project_id) is None:
            raise MutationError(f"There is no project {project_id!r}.")
        if project_id not in projects:
            projects.append(project_id)
    moment = now()
    token = mint_enrol_token()
    worker = Worker(
        id=f"worker-{uuid4().hex[:12]}",
        name=cleaned_name,
        labels=cleaned_labels,
        project_ids=projects,
        enrol_hash=hash_secret(token),
        enrol_expires_at=instant_text(moment + ENROL_LIFETIME),
        created_by=actor,
        created_at=instant_text(moment),
    )
    try:
        store.save_worker(worker)
    except INTEGRITY_ERRORS as exc:
        raise MutationError(f"There is already a worker named {cleaned_name}.") from exc
    given: list[Resource] = []
    if wanted:
        # The command that adds a worker is host-level already: it runs at the
        # server's terminal (``foreman worker add``).
        given = set_worker_resources(
            store, worker.name, holders=wanted, host_level=True, actor=actor, now=now
        )
    return AddedWorker(worker=worker, enrol_token=token, resources=tuple(given))


def enrol_worker(store: ForemanStore, token: str, *, now: Clock = _utc_now) -> EnrolledWorker:
    """Exchange a one-time token for the worker's own credential. A copy of the database takes no worker."""

    store.refuse_on_a_copy()
    refusal = WorkerRefused(
        "This enrol token is not known, was used already or has expired. "
        "Add the worker again on the server (`foreman worker add`)."
    )
    presented = (token or "").strip()
    if not presented.startswith(ENROL_TOKEN_PREFIX):
        raise refusal
    moment = now()
    worker = store.worker_by_enrol_hash(hash_secret(presented))
    if worker is None or worker.is_revoked or not worker.enrol_expires_at:
        raise refusal
    if instant_of(worker.enrol_expires_at) < moment:
        raise refusal
    credential = mint_worker_credential()
    if not store.enrol_worker(
        worker.id,
        enrol_hash=hash_secret(presented),
        credential_hash=hash_secret(credential),
        at=instant_text(moment),
    ):
        raise refusal
    return EnrolledWorker(worker=store.get_worker(worker.id) or worker, credential=credential)


def revoke_worker(store: ForemanStore, name: str, *, now: Clock = _utc_now) -> Worker:
    """End a worker: it opens nothing more, and the step it holds is lost."""

    worker = store.get_worker_by_name((name or "").strip().lower())
    if worker is None:
        raise MutationError(f"There is no worker named {name}.")
    store.revoke_worker(worker.id, instant_text(now()))
    return store.get_worker(worker.id) or worker


def worker_of_credential(
    store: ForemanStore, presented: str | None, *, now: Clock = _utc_now
) -> Worker | None:
    """The worker a credential is, noting that it was seen; ``None`` for any other.

    Every request a worker makes for itself begins here, so on a copy of the
    database it is refused (``DatabaseCopyError``) before it is offered a step.
    """

    store.refuse_on_a_copy()
    text = (presented or "").strip()
    if not text.startswith(WORKER_CREDENTIAL_PREFIX):
        return None
    worker = store.worker_by_credential_hash(hash_secret(text))
    if worker is None or worker.is_revoked:
        return None
    _seen(store, worker.id, now())
    return worker


def _seen(store: ForemanStore, worker_id: str, moment: datetime) -> None:
    """Note a worker's call; one within ``WORKER_SEEN_EVERY`` of the last noted changes nothing."""

    store.touch_worker(
        worker_id,
        instant_text(moment),
        unless_seen_since=instant_text(moment - WORKER_SEEN_EVERY),
    )


#: The outcomes a worker reports of updating itself (``foreman.worker.selfupdate``).
SELF_UPDATE_OUTCOMES: tuple[str, ...] = (
    "updated",
    "dirty",
    "pull_failed",
    "nothing_newer",
    "server_commit_missing",
    "install_failed",
    "rollback_failed",
)
_SELF_UPDATE_MESSAGE_LIMIT = 2000
_COMMIT_LIMIT = 64


def record_self_update(
    store: ForemanStore, worker: Worker, report: dict[str, Any], *, now: Clock = _utc_now
) -> dict[str, Any]:
    """Keep what a worker says it did when it looked at the server's commit.

    Only the last report is kept; the worker's own log holds the others.
    What it says is a worker's text, kept and later printed on a terminal
    (``foreman worker list``): each part is made one line with no control
    character in it, so none can carry a terminal's escape sequences.
    """

    outcome = str(report.get("outcome") or "")
    if outcome not in SELF_UPDATE_OUTCOMES:
        raise MutationError(
            f"A self-update's outcome is one of {', '.join(SELF_UPDATE_OUTCOMES)}, not {outcome!r}."
        )

    def commit(name: str) -> str | None:
        value = report.get(name)
        return (one_line(str(value))[:_COMMIT_LIMIT] or None) if value else None

    kept = {
        "outcome": outcome,
        "message": one_line(str(report.get("message") or ""))[:_SELF_UPDATE_MESSAGE_LIMIT],
        "server_commit": commit("server_commit"),
        "from_commit": commit("from_commit"),
        "to_commit": commit("to_commit"),
        "at": instant_text(now()),
    }
    store.record_worker_self_update(worker.id, kept)
    return kept


def offered_step(store: ForemanStore, worker: Worker) -> WorkerStep | None:
    """The oldest waiting step this worker may take, or nothing."""

    for step in store.queued_worker_steps(worker.id):
        if worker.may_serve(step.project_id, step.labels):
            return step
    return None


def step_lease_seconds(store: ForemanStore, project_id: str) -> float:
    """How long a step of this project may go unrenewed: the project's setting."""

    project = store.get_project(project_id)
    if project is None:
        return STEP_LEASE_SECONDS
    try:
        return float(settings_of(project).worker_step_lease_seconds)
    except SettingsError:
        return STEP_LEASE_SECONDS


def acquire_step(
    store: ForemanStore,
    worker: Worker,
    step_id: str,
    *,
    lease_seconds: float | None = None,
    now: Clock = _utc_now,
) -> AcquiredStep:
    """Take a waiting step under a lease; the answer carries its own credential."""

    step = store.get_worker_step(step_id)
    if step is None or not worker.may_serve(step.project_id, step.labels):
        raise WorkerRefused("There is no such step for this worker.")
    if lease_seconds is None:
        lease_seconds = step_lease_seconds(store, step.project_id)
    moment = now()
    token = mint_step_token()
    gateway_token = mint_gateway_token()
    taken = store.acquire_worker_step(
        step_id,
        worker_id=worker.id,
        token_hash=hash_secret(token),
        gateway_token_hash=hash_secret(gateway_token),
        lease_expires_at=instant_text(moment + timedelta(seconds=lease_seconds)),
        at=instant_text(moment),
    )
    if taken is None:
        raise WorkerRefused("This step was taken by another worker, or is no longer waiting.")
    return AcquiredStep(
        step=taken, step_token=token, gateway_token=gateway_token, lease_seconds=lease_seconds
    )


def step_of_token(
    store: ForemanStore, presented: str | None, *, now: Clock = _utc_now
) -> WorkerStep | None:
    """The step a step credential is for; ``None`` once the step ended or was lost.

    A worker running a step calls with the step's credential, not its own
    (renewals, events, the finish), so its worker is noted as seen here.
    """

    text = (presented or "").strip()
    if not text.startswith(STEP_TOKEN_PREFIX):
        return None
    step = store.worker_step_by_token_hash(hash_secret(text))
    if step is not None and step.worker_id:
        _seen(store, step.worker_id, now())
    return step


def step_of_gateway_token(
    store: ForemanStore, presented: str | None, *, now: Clock = _utc_now
) -> WorkerStep | None:
    """The running step a gateway credential is for; ``None`` once it is not running.

    A step whose lease ran out is not running, though nothing has said so
    yet: its agent reaches no model from then on.
    """

    text = (presented or "").strip()
    if not text.startswith(GATEWAY_TOKEN_PREFIX):
        return None
    step = store.worker_step_by_gateway_hash(hash_secret(text))
    if step is None:
        return None
    if step.lease_expires_at and instant_of(step.lease_expires_at) < now():
        return None
    return step


def record_gateway_usage(
    store: ForemanStore,
    step: WorkerStep,
    provider: str,
    usage: ModelUsage,
    *,
    now: Clock = _utc_now,
) -> None:
    """Count one answer's tokens for the step, its task and the model."""

    store.add_gateway_usage(
        step_id=step.id,
        project_id=step.project_id,
        task_id=step.task_id,
        provider=provider,
        usage=usage,
        at=instant_text(now()),
    )


_NOT_YOURS = "This step is not this worker's any more: it was cancelled, declared lost, or ended."


def renew_step(
    store: ForemanStore,
    step: WorkerStep,
    fencing: int,
    *,
    lease_seconds: float | None = None,
    now: Clock = _utc_now,
) -> bool:
    """Extend a step's lease. True when the server asks the worker to stop it.

    A cancelled step still answers, once, so its worker stops the agent; a
    step that was lost, or a call with an older fencing number, is refused.
    """

    current = store.get_worker_step(step.id)
    if current is None or current.fencing != fencing:
        raise WorkerRefused(_NOT_YOURS)
    if current.state == "cancelled":
        return True
    if lease_seconds is None:
        lease_seconds = step_lease_seconds(store, step.project_id)
    if not store.renew_worker_step(
        step.id,
        fencing=fencing,
        lease_expires_at=instant_text(now() + timedelta(seconds=lease_seconds)),
    ):
        raise WorkerRefused(_NOT_YOURS)
    return False


def record_step_events(
    store: ForemanStore, step: WorkerStep, fencing: int, events: Sequence[Mapping[str, Any]]
) -> int:
    """Keep a numbered batch of a step's events; the last number the server holds."""

    if len(events) > MAX_EVENTS_PER_BATCH:
        raise MutationError(f"A batch carries at most {MAX_EVENTS_PER_BATCH} events.")
    batch: list[WorkerStepEvent] = []
    for item in events:
        seq, event_type = item.get("seq"), item.get("event_type")
        payload = item.get("payload") or {}
        if (
            not isinstance(seq, int)
            or isinstance(seq, bool)
            or seq < 1
            or not isinstance(event_type, str)
            or not event_type
            or not isinstance(payload, dict)
        ):
            raise MutationError(
                "An event carries `seq` (a number from 1), `event_type` and a `payload` object."
            )
        refusal = refused_worker_event(event_type, payload)
        if refusal is not None:
            # A worker's stream is its agent's or a command's: an engine's
            # type on it would read as something the engine ran or saw
            # (FOR-F121), and a part it added is its word, a message after the
            # text and nothing else (FOR-298). The batch is refused whole.
            raise MutationError(refusal)
        event = WorkerStepEvent(seq=seq, event_type=event_type, payload=dict(payload))
        if isinstance(item.get("timestamp"), str) and item["timestamp"]:
            event.timestamp = item["timestamp"]
        batch.append(event)
    acknowledged = store.append_worker_step_events(step.id, fencing=fencing, events=batch)
    if acknowledged is None:
        raise WorkerRefused(_NOT_YOURS)
    return acknowledged


#: The most of a refusal's reason that is kept: it can quote what the worker sent.
_REFUSAL_LIMIT = 2000


def end_step_with_refused_events(
    store: ForemanStore, step: WorkerStep, fencing: int, reason: str, *, now: Clock = _utc_now
) -> None:
    """End a step whose events the server refused, keeping why (FOR-F180).

    The worker gives a step up when a batch of it is refused, and would only
    fall silent: the step would read as a worker that stopped answering, and
    be sent again to meet the same refusal. The engine reads the reason here
    (``runner.worker_steps``), records it on the run and sends nothing again.
    """

    if not store.lose_worker_step(
        step.id,
        fencing=fencing,
        at=instant_text(now()),
        result={EVENTS_REFUSED: one_line(reason)[:_REFUSAL_LIMIT] or "No reason was given."},
    ):
        raise WorkerRefused(_NOT_YOURS)


def finish_step(
    store: ForemanStore,
    step: WorkerStep,
    fencing: int,
    result: Mapping[str, Any],
    *,
    now: Clock = _utc_now,
) -> None:
    """End a step with how its run ended (``runner.wire.result_of``)."""

    if not store.finish_worker_step(
        step.id, fencing=fencing, result=dict(result), at=instant_text(now())
    ):
        current = store.get_worker_step(step.id)
        if current is not None and current.state == "cancelled" and current.fencing == fencing:
            # The server stopped waiting for it; there is nothing to keep.
            return
        raise WorkerRefused(_NOT_YOURS)
