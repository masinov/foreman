"""The worker protocol (ADR-0047 section 4): enrol, poll, acquire, renew, events, finish.

These routes take a worker's own secrets and no person's session: the
one-time enrol token, the worker's credential (poll and acquire) and the
credential of one step (renew, events, finish). ``GET /workers`` is the
exception: it is an administrator's list of them.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from ...domain.actors import person_actor
from ...domain.gateway import configured_providers
from ...engine.command_holds import ACTIONS as HOLD_ACTIONS
from ...engine.command_holds import CommandHolds, HoldPlace, answer_action
from ...engine.step_notes import claimed_step_config
from ...domain.workers import POLL_SECONDS, STEP_RENEW_SECONDS, Worker, WorkerStep
from ...mutations import MutationError, workers
from ...mutations.authority import NotAllowed
from ...program_code import running_code
from ...services import workers as worker_reads
from ...services.errors import InvalidRequestError, UnauthenticatedError
from ...store import ForemanStore
from ..context import ACTING_PERSON, ApiContext, open_store, presented_token
from ...repo.git import GitError
from ...repo.transport import MAX_BUNDLE_BYTES, MODE_BRANCH, apply_commits, write_bundle
from ..schemas import (
    WorkerCreate,
    WorkerEnrol,
    WorkerEvents,
    WorkerFinish,
    WorkerHold,
    WorkerPoll,
    WorkerRenew,
    WorkerRepository,
    WorkerSelfUpdate,
    body_as,
)

#: How often a held poll looks for a step.
_POLL_EVERY_SECONDS = 1.0


async def _events_or_refusal(request: Request) -> WorkerEvents | InvalidRequestError:
    """The batch a worker sent, or why its body is refused, for the route to put on record."""

    try:
        return await body_as(WorkerEvents)(request)
    except InvalidRequestError as exc:
        return exc


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    #: The code this server runs, told to its workers at each poll: one
    #: started with ``--self-update`` brings its own checkout to it.
    server_code = running_code().to_dict()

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

    def the_running_step(request: Request, step_id: str, fencing: int) -> WorkerStep:
        """The step, when it is still this caller's to work on."""

        with open_store(ctx.db_path) as store:
            step = the_step(store, request, step_id)
        if step.state != "running" or step.fencing != fencing:
            raise workers.WorkerRefused(
                "This step is not this worker's any more: it was cancelled, declared lost, or ended."
            )
        return step

    def _temporary_bundle() -> Path:
        descriptor, name = tempfile.mkstemp(prefix="foreman-bundle-", suffix=".bundle")
        os.close(descriptor)
        return Path(name)

    @router.get("/workers")
    def list_workers() -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator sees the server's workers.")
        return ctx.with_store(worker_reads.list_workers)

    @router.post("/workers", status_code=201)
    def create_worker(body: WorkerCreate = Depends(body_as(WorkerCreate))) -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator adds workers.")

        def _add(store: ForemanStore) -> dict[str, Any]:
            try:
                added = workers.add_worker(
                    store,
                    name=body.name,
                    labels=body.labels,
                    project_ids=body.project_ids,
                    actor=person_actor(person.id),
                )
            except MutationError as exc:
                raise InvalidRequestError(str(exc)) from exc
            return {
                "worker": worker_reads.worker_payload(added.worker),
                "enrol_token": added.enrol_token,
            }

        return ctx.with_store(_add)

    @router.post("/workers/{worker_name}/revoke")
    def revoke_worker(worker_name: str) -> dict[str, Any]:
        person = ACTING_PERSON.get()
        if person is None or not person.is_administrator:
            raise NotAllowed("Only an administrator revokes workers.")

        def _revoke(store: ForemanStore) -> dict[str, Any]:
            try:
                worker = workers.revoke_worker(store, worker_name)
            except MutationError as exc:
                raise InvalidRequestError(str(exc)) from exc
            return {"worker": worker_reads.worker_payload(worker)}

        return ctx.with_store(_revoke)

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
                        "instance_id": step.instance_id,
                        "backend": step.backend,
                    },
                    "server_code": server_code,
                }
            if time.monotonic() >= deadline:
                return {"step": None, "server_code": server_code}
            time.sleep(min(_POLL_EVERY_SECONDS, max(0.05, deadline - time.monotonic())))

    @router.post("/worker/self-update")
    def self_update(
        request: Request, body: WorkerSelfUpdate = Depends(body_as(WorkerSelfUpdate))
    ) -> dict[str, Any]:
        """What the worker did when it looked at this server's commit; the last one is kept."""

        with open_store(ctx.db_path) as store:
            worker = the_worker(store, request)
            try:
                kept = workers.record_self_update(store, worker, body.model_dump())
            except MutationError as exc:
                raise InvalidRequestError(str(exc), field="outcome") from exc
        return {"self_update": kept}

    @router.post("/worker/steps/{step_id}/acquire")
    def acquire(step_id: str, request: Request) -> dict[str, Any]:
        # What can fail is read before the claim: once the step is the
        # worker's, an error answered here would leave it held by a worker
        # that never heard of it, until its lease ran out (FOR-F227).
        providers = configured_providers()
        with open_store(ctx.db_path) as store:
            worker = the_worker(store, request)
            acquired = workers.acquire_step(store, worker, step_id)
            # Machine notes are added here, on the server, for the worker that
            # claimed the step (ADR-0053 decision 7), and server-only handover
            # metadata is stripped before returning the step configuration.
            config = claimed_step_config(store, worker, acquired.step)
        step = acquired.step
        return {
            "id": step.id,
            "project_id": step.project_id,
            "task_id": step.task_id,
            # The workflow instance it belongs to: its task's, or a sprint's
            # when it has no task (FOR-278).
            "instance_id": step.instance_id,
            "backend": step.backend,
            "config": config,
            "fencing": step.fencing,
            "step_token": acquired.step_token,
            # Where the step's agent reaches its model (ADR-0047 section 7):
            # the providers this server holds a key for, and the credential
            # that opens its relay to them.
            "gateway": {
                "providers": providers,
                "token": acquired.gateway_token if providers else None,
            },
            "lease_seconds": acquired.lease_seconds,
            "renew_seconds": STEP_RENEW_SECONDS,
        }

    @router.post("/worker/steps/{step_id}/renew")
    def renew(
        step_id: str, request: Request, body: WorkerRenew = Depends(body_as(WorkerRenew))
    ) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            step = the_step(store, request, step_id)
            cancel = workers.renew_step(store, step, body.fencing)
            lease_seconds = workers.step_lease_seconds(store, step.project_id)
        return {"cancel": cancel, "lease_seconds": lease_seconds}

    @router.post("/worker/steps/{step_id}/events")
    def events(
        step_id: str, request: Request, body: Any = Depends(_events_or_refusal)
    ) -> dict[str, Any]:
        """Keep a batch of a step's events; one that is refused ends the step.

        The refusal is the server's decision, so the step ends with its
        reason for the run's record, whether the body or an event in it was
        refused, rather than when the worker, which gives up, falls silent.
        """

        with open_store(ctx.db_path) as store:
            step = the_step(store, request, step_id)
            if isinstance(body, InvalidRequestError):
                # The body says no fencing number that can be read; the
                # step's credential is of its present holder alone.
                workers.end_step_with_refused_events(store, step, step.fencing, str(body))
                raise body
            if step.state == "cancelled" and step.fencing == body.fencing:
                # The server stopped reading: the worker stops the agent.
                return {"acknowledged": None, "cancel": True}
            try:
                acknowledged = workers.record_step_events(store, step, body.fencing, body.events)
            except workers.WorkerRefused:
                raise
            except MutationError as exc:
                workers.end_step_with_refused_events(store, step, body.fencing, str(exc))
                raise InvalidRequestError(str(exc), field="events") from exc
        return {"acknowledged": acknowledged, "cancel": False}

    @router.post("/worker/steps/{step_id}/repository")
    def repository(
        step_id: str, request: Request, body: WorkerRepository = Depends(body_as(WorkerRepository))
    ) -> Response:
        """The commit the step works on, as a git bundle (ADR-0047 section 6).

        The worker says which commits it holds, and the bundle leaves their
        history out. No content when it already holds the step's commit.
        """

        step = the_running_step(request, step_id, body.fencing)
        described = step.config.get("repository")
        if not isinstance(described, dict) or not described.get("head"):
            raise workers.WorkerRefused("This step works on no repository.")
        extra: list[str] = []
        merge_target = described.get("merge_target")
        if isinstance(merge_target, dict) and merge_target.get("commit"):
            extra.append(str(merge_target["commit"]))
        bundle = _temporary_bundle()
        try:
            packed = write_bundle(
                str(step.config.get("working_dir") or ""),
                str(described["head"]),
                bundle,
                name=step.id,
                have=[str(sha) for sha in body.have],
                extra=extra,
            )
        except GitError as exc:
            bundle.unlink(missing_ok=True)
            raise workers.WorkerRefused(str(exc)) from exc
        if not packed:
            bundle.unlink(missing_ok=True)
            return Response(status_code=204)
        return FileResponse(
            bundle,
            media_type="application/octet-stream",
            background=BackgroundTask(bundle.unlink, missing_ok=True),
        )

    @router.post("/worker/steps/{step_id}/commits")
    async def commits(step_id: str, request: Request, fencing: int = 0) -> dict[str, Any]:
        """Take a worker's commits, as a git bundle, onto the task's branch.

        Only a step that works on its task's own branch sends any, and only
        commits that continue the branch from where the server has it are
        taken (``repo.transport.apply_commits``). The forge hears of them
        from the server alone.
        """

        step = await run_in_threadpool(the_running_step, request, step_id, fencing)
        described = step.config.get("repository")
        if not isinstance(described, dict) or described.get("mode") != MODE_BRANCH:
            raise workers.WorkerRefused(
                "This step works on a copy of its commit: nothing it commits is taken."
            )
        bundle = _temporary_bundle()
        try:
            size = 0
            with bundle.open("wb") as handle:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_BUNDLE_BYTES:
                        raise workers.WorkerRefused("The bundle is too large.")
                    handle.write(chunk)
            try:
                applied = await run_in_threadpool(
                    apply_commits,
                    str(step.config.get("working_dir") or ""),
                    str(described.get("branch") or ""),
                    bundle,
                    name=step.id,
                )
            except GitError as exc:
                raise workers.WorkerRefused(str(exc)) from exc
        finally:
            bundle.unlink(missing_ok=True)
        return {"applied": applied.moved, "before": applied.before, "after": applied.after}

    @router.post("/worker/steps/{step_id}/holds/{hold_action}")
    def hold(
        step_id: str,
        hold_action: str,
        request: Request,
        body: WorkerHold = Depends(body_as(WorkerHold)),
    ) -> dict[str, Any]:
        """A command of the step's agent holds a resource (``foreman resource hold``, ADR-0051 R3).

        The worker passes on what its agent asks, with the step's
        credential; the hold is the step's task's, and its machine's
        resources are the worker's own.
        """

        if hold_action not in HOLD_ACTIONS:
            raise InvalidRequestError(f"No hold action {hold_action!r}.", field="hold_action")
        step = the_running_step(request, step_id, body.fencing)
        if step.task_id is None and step.instance_id is None:
            raise workers.WorkerRefused("This step has neither a task nor a workflow instance.")
        place = HoldPlace(
            project_id=step.project_id,
            task_id=step.task_id,
            instance_id=step.instance_id if step.task_id is None else None,
            worker_id=step.worker_id,
            holder_id=f"worker-step:{step.id}",
        )
        with open_store(ctx.db_path) as store:
            return answer_action(CommandHolds(store), place, hold_action, body.model_dump())

    @router.post("/worker/steps/{step_id}/finish")
    def finish(
        step_id: str, request: Request, body: WorkerFinish = Depends(body_as(WorkerFinish))
    ) -> dict[str, Any]:
        with open_store(ctx.db_path) as store:
            workers.finish_step(store, the_step(store, request, step_id), body.fencing, body.result)
        return {"finished": True}

    return router
