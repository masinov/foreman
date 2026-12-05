"""The worker protocol (ADR-0047 section 4): enrol, poll, acquire, renew, events, finish.

These routes take a worker's own secrets and no person's session: the
one-time enrol token, the worker's credential (poll and acquire) and the
credential of one step (renew, events, finish). ``GET /workers`` is the
exception: it is an administrator's list of them.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request

from ...domain.gateway import configured_providers
from ...domain.workers import POLL_SECONDS, STEP_LEASE_SECONDS, STEP_RENEW_SECONDS, Worker, WorkerStep
from ...mutations import MutationError, workers
from ...mutations.authority import NotAllowed
from ...services import workers as worker_reads
from ...services.errors import InvalidRequestError, UnauthenticatedError
from ...store import ForemanStore
from ..context import ACTING_PERSON, ApiContext, open_store, presented_token
from ..schemas import WorkerEnrol, WorkerEvents, WorkerFinish, WorkerPoll, WorkerRenew, body_as

#: How often a held poll looks for a step.
_POLL_EVERY_SECONDS = 1.0


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()

    def the_worker(store: ForemanStore, request: Request) -> Worker:
        worker = workers.worker_of_credential(store, presented_token(request))
        if worker is None:
            raise UnauthenticatedError(
                "Unauthorized: this worker's credential is not known or was revoked."
            )
        return worker

    def the_step(store: ForemanStore, request: Request, step_id: str) -> WorkerStep:
        step = workers.step_of_token(store, presented_token(request))
        if step is None or step.id != step_id:
            raise workers.WorkerRefused(
                "This step is not this worker's any more: it was cancelled, declared lost, or ended."
            )
        return step

    @router.get("/workers")
    def list_workers() -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator sees the server's workers.")
        return ctx.with_store(worker_reads.list_workers)

    @router.post("/worker/enrol")
    def enrol(body: WorkerEnrol = Depends(body_as(WorkerEnrol))) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            enrolled = workers.enrol_worker(store, body.token)
        return {
            "worker_id": enrolled.worker.id,
            "name": enrolled.worker.name,
            "labels": list(enrolled.worker.labels),
            "credential": enrolled.credential,
        }

    @router.post("/worker/poll")
    def poll(request: Request, body: WorkerPoll = Depends(body_as(WorkerPoll))) -> dict[str, Any]:
        """Hold the request until a step this worker may take is waiting, or the wait ends."""

        deadline = time.monotonic() + max(0.0, min(float(body.wait_seconds), POLL_SECONDS))
        while True:
            # A connection is taken for each look, not held for the wait.
            with open_store(ctx.db_path) as store:
                worker = the_worker(store, request)
                step = workers.offered_step(store, worker)
            if step is not None:
                return {
                    "step": {
                        "id": step.id,
                        "project_id": step.project_id,
                        "task_id": step.task_id,
                        "backend": step.backend,
                    }
                }
            if time.monotonic() >= deadline:
                return {"step": None}
            time.sleep(min(_POLL_EVERY_SECONDS, max(0.05, deadline - time.monotonic())))

    @router.post("/worker/steps/{step_id}/acquire")
    def acquire(step_id: str, request: Request) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            acquired = workers.acquire_step(store, the_worker(store, request), step_id)
        step = acquired.step
        providers = configured_providers()
        return {
            "id": step.id,
            "project_id": step.project_id,
            "task_id": step.task_id,
            "backend": step.backend,
            "config": step.config,
            "fencing": step.fencing,
            "step_token": acquired.step_token,
            # Where the step's agent reaches its model (ADR-0047 section 7):
            # the providers this server holds a key for, and the credential
            # that opens its relay to them.
            "gateway": {
                "providers": providers,
                "token": acquired.gateway_token if providers else None,
            },
            "lease_seconds": STEP_LEASE_SECONDS,
            "renew_seconds": STEP_RENEW_SECONDS,
        }

    @router.post("/worker/steps/{step_id}/renew")
    def renew(
        step_id: str, request: Request, body: WorkerRenew = Depends(body_as(WorkerRenew))
    ) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            cancel = workers.renew_step(store, the_step(store, request, step_id), body.fencing)
        return {"cancel": cancel, "lease_seconds": STEP_LEASE_SECONDS}

    @router.post("/worker/steps/{step_id}/events")
    def events(
        step_id: str, request: Request, body: WorkerEvents = Depends(body_as(WorkerEvents))
    ) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            step = the_step(store, request, step_id)
            if step.state == "cancelled" and step.fencing == body.fencing:
                # The server stopped reading: the worker stops the agent.
                return {"acknowledged": None, "cancel": True}
            try:
                acknowledged = workers.record_step_events(store, step, body.fencing, body.events)
            except workers.WorkerRefused:
                raise
            except MutationError as exc:
                raise InvalidRequestError(str(exc), field="events") from exc
        return {"acknowledged": acknowledged, "cancel": False}

    @router.post("/worker/steps/{step_id}/finish")
    def finish(
        step_id: str, request: Request, body: WorkerFinish = Depends(body_as(WorkerFinish))
    ) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            workers.finish_step(store, the_step(store, request, step_id), body.fencing, body.result)
        return {"finished": True}

    return router
