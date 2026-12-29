"""The manager chat."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ...services.errors import NotFoundError, InvalidRequestError
from ...manager.agent import (
    MANAGER_BUSY,
    clear_session as meta_clear_session,
    describe_page_context,
    get_history as meta_get_history,
    process_message as meta_process_message,
)
from ...manager.digest import build_attention_digest
from ...manager.planning import PlanningError, planning_request, settle_plan
from ...domain.actors import person_actor
from ...domain.models import Project
from ...domain.on_a_copy import refuse_on_a_copy
from ...services.actors import show_actors
from ..context import (
    ACTING_PERSON,
    ApiContext,
    open_shared_store,
    open_store,
    read_json_body,
)


def _refuse_while_answering(store: Any, project_id: str) -> None:
    """One message at a time: refuse a new one, or clearing, mid-reply."""

    if store.meta_reply_in_progress(project_id):
        raise InvalidRequestError(MANAGER_BUSY)


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()

    # Neither route that starts a reply is async: what it reads of the database
    # first, it reads on a worker thread. The reply then streams on the event
    # loop, and ``process_message`` keeps its database on a thread of its own.
    def _reply(project: Project, message: str, **turn: Any) -> StreamingResponse:
        # The turn would store the message and then start the agent, with the answer
        # already begun: on a copy of the database it is refused before either.
        refuse_on_a_copy()
        return StreamingResponse(
            meta_process_message(
                project.id,
                message,
                open_store=lambda: open_shared_store(ctx.db_path),
                project=project,
                **turn,
            ),
            media_type="application/x-ndjson",
            headers={"X-Accel-Buffering": "no"},
        )

    @router.post(
        "/projects/{project_id}/meta/message", dependencies=[Depends(ctx.require_manager)]
    )
    def meta_message(
        project_id: str, data: dict[str, Any] = Depends(read_json_body)
    ) -> StreamingResponse:
        message = str(data.get("message", "")).strip()
        plan = data.get("plan")
        if plan is not None and not isinstance(plan, dict):
            raise InvalidRequestError("plan must be an object.")
        if not message and plan is None:
            raise InvalidRequestError("message cannot be empty.")
        try:
            page_context = describe_page_context(data.get("context"))
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc

        with open_store(ctx.db_path) as store:
            project = store.get_project(project_id)
            if project is None:
                raise NotFoundError(f"Project not found: {project_id}")
            _refuse_while_answering(store, project_id)
            planned = None
            if plan is not None:
                # Refused here, before a turn starts: a sprint with no goal
                # or a task already underway is not something to plan.
                try:
                    planned = planning_request(store, project, plan)
                except PlanningError as exc:
                    raise InvalidRequestError(str(exc)) from exc

        person = ACTING_PERSON.get()
        actor = person_actor(person.id) if person is not None else None
        if planned is None:
            return _reply(project, message, page_context=page_context, actor=actor)
        return _reply(
            project,
            planned.says,
            page_context=page_context,
            origin="plan",
            instructions=planned.instructions,
            after_turn=lambda store, turn_id: settle_plan(store, project, planned, turn_id),
            actor=actor,
        )

    @router.get("/projects/{project_id}/meta/history")
    def meta_history(
        project_id: str,
        limit: int = 50,
        before: str | None = None,
    ) -> dict[str, Any]:

        with open_store(ctx.db_path) as store:
            if store.get_project(project_id) is None:
                raise NotFoundError(f"Project not found: {project_id}")
            turns, has_more = meta_get_history(
                store, project_id, limit=limit, before_id=before
            )
            # Clearing the conversation declines these; the dialog says how many.
            turns = show_actors(store, turns)
            _, waiting = store.page_proposals(project_id, states=["proposed"], limit=0)
        return {
            "project_id": project_id,
            "turns": turns,
            "has_more": has_more,
            "waiting_proposals": waiting,
        }

    @router.delete("/projects/{project_id}/meta/session")
    def clear_meta_session(project_id: str, requested_by: str | None = None) -> dict[str, Any]:

        ctx.require_manager()
        with open_store(ctx.db_path) as store:
            if store.get_project(project_id) is None:
                raise NotFoundError(f"Project not found: {project_id}")
            _refuse_while_answering(store, project_id)
            person = ACTING_PERSON.get()
            declined = meta_clear_session(
                store,
                project_id,
                via="dashboard",
                actor=person_actor(person.id) if person else (requested_by or "").strip() or None,
            )
        return {"project_id": project_id, "cleared": True, "declined_proposals": declined}

    @router.post(
        "/projects/{project_id}/meta/supervise", dependencies=[Depends(ctx.require_manager)]
    )
    def meta_supervise(
        project_id: str, data: dict[str, Any] = Depends(read_json_body)
    ) -> Response:
        event_id = str(data.get("event_id", "")).strip()
        if not event_id:
            raise InvalidRequestError("event_id is required.")

        # Validate and run the idempotency check up front, before streaming.
        with open_store(ctx.db_path) as store:
            project = store.get_project(project_id)
            if project is None:
                raise NotFoundError(f"Project not found: {project_id}")
            _refuse_while_answering(store, project_id)
            event = store.get_event(event_id)
            if (
                event is None
                or event.project_id != project_id
                or event.event_type != "engine.attention_needed"
            ):
                raise InvalidRequestError(
                    "event_id must reference an engine.attention_needed event "
                    "for this project."
                )
            if store.has_consumed_supervision_event(project_id, event_id):
                return JSONResponse(
                    {"error": "supervision event already consumed"},
                    status_code=409,
                )
            digest = build_attention_digest(
                store,
                project,
                trigger=str(event.payload.get("trigger", "task_blocked")),
                task_id=event.payload.get("task_id"),
            )
        return _reply(project, digest, origin="supervision", consumed_event_id=event_id)

    return router
