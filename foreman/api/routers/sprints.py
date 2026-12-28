"""Sprints, their tasks, their events and the live event stream."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from ...services.sprints import (
    ACTIVITY_EVENT_LIMIT,
    STREAM_BATCH_LIMIT,
)
from ...services.errors import (
    InvalidRequestError,
)
from ..streaming import event_stream_response
from ..schemas import SprintCreate, SprintMove, TaskCreate, body_as, responsible_in
from ...services.task_models import SprintActivity
from ...services.task_reads import TaskReads
from ..context import (
    DEFAULT_PAGE_LIMIT,
    MAX_EVENTS_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    split_values,
    ApiContext,
    read_json_body,
)


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/projects/{project_id}/sprints")
    def list_project_sprints(
        project_id: str,
        status: list[str] = Query(default=[]),
        q: str | None = None,
        limit: int | None = Query(default=None, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
        order: str = "queue",
    ) -> dict[str, Any]:
        statuses = split_values(status)
        return with_api(
            lambda api: api.sprints.list_project_sprints(
                project_id,
                statuses=statuses,
                query=q,
                limit=limit,
                offset=offset,
                order=order,
            )
        )

    @router.post("/projects/{project_id}/sprints")
    def create_sprint(
        project_id: str, body: SprintCreate = Depends(body_as(SprintCreate))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.sprints.create_sprint(
                project_id,
                title=body.title,
                goal=body.goal,
                initial_tasks=body.initial_tasks,
                workflow=body.workflow,
            )
        )

    @router.get("/sprints/{sprint_id}")
    def get_sprint(sprint_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.sprints.get_sprint(sprint_id))

    @router.get("/sprints/{sprint_id}/workflow")
    def get_sprint_workflow(sprint_id: str) -> dict[str, Any]:
        """The workflow a sprint runs through, the step it is at and its visits (ADR-0053)."""

        return with_api(lambda api: api.definitions.get_sprint_workflow(sprint_id))

    @router.get("/sprints/{sprint_id}/tasks")
    def list_sprint_tasks(sprint_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.sprints.list_sprint_tasks(sprint_id))

    @router.get("/sprints/{sprint_id}/needs-you")
    def list_sprint_needs_you(
        sprint_id: str,
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """What of the sprint waits for a person: its tasks', and the sprint's own."""

        return with_api(
            lambda api: api.workspace.list_needs_you(sprint_id=sprint_id, limit=limit, offset=offset)
        )

    @router.get("/sprints/{sprint_id}/findings")
    def list_sprint_findings(sprint_id: str) -> dict[str, Any]:
        """The findings reported while the sprint's tasks ran, with their state now."""

        return with_api(lambda api: api.findings.list_sprint_findings(sprint_id))

    @router.post("/sprints/{sprint_id}/tasks")
    def create_task(
        sprint_id: str, body: TaskCreate = Depends(body_as(TaskCreate))
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.tasks.create_task(
                sprint_id,
                title=body.title,
                task_type=body.task_type,
                acceptance_criteria=body.acceptance_criteria,
                description=body.description,
                depends_on=body.depends_on,
                rests_on=body.rests_on,
                labels=body.labels,
                responsible=responsible_in(body),
            )
        )

    @router.get("/sprints/{sprint_id}/events")
    def list_sprint_events(
        sprint_id: str,
        limit: str = str(ACTIVITY_EVENT_LIMIT),
        after: str | None = None,
        before: str | None = None,
        type: list[str] = Query(default=[]),
    ) -> dict[str, Any]:
        event_types = split_values(type)
        try:
            parsed_limit = int(limit)
        except ValueError as exc:
            raise InvalidRequestError("Invalid limit") from exc
        if parsed_limit < 1:
            raise InvalidRequestError("Invalid limit")
        parsed_limit = min(parsed_limit, MAX_EVENTS_PAGE_LIMIT)
        return with_api(
            lambda api: api.sprints.list_sprint_events(
                sprint_id,
                limit=parsed_limit,
                after_event_id=after,
                before_event_id=before,
                event_types=event_types or None,
            )
        )

    @router.get("/sprints/{sprint_id}/activity", response_model=SprintActivity)
    def list_sprint_activity(
        sprint_id: str,
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
        only: str | None = None,
        by: str | None = None,
    ) -> SprintActivity:
        """What happened to the sprint's tasks, newest first.

        ``only=problems`` keeps send-backs and failures; ``by`` keeps what one
        role did, or ``user`` or ``foreman`` (the ``who`` the response lists).
        """

        if only not in (None, "", "problems"):
            raise InvalidRequestError("only must be 'problems'.")
        return ctx.with_store(
            lambda store: TaskReads(store).list_sprint_activity(
                sprint_id, limit=limit, offset=offset, problems=only == "problems", by=by
            )
        )

    @router.get("/sprints/{sprint_id}/stream")
    # Not async: its check reads the database, so it runs on a worker thread.
    def stream_sprint_events(
        sprint_id: str,
        request: Request,
        after: str | None = None,
    ) -> StreamingResponse:
        with_api(lambda api: api.sprints.get_sprint(sprint_id))

        return event_stream_response(
            ctx,
            request,
            after=after,
            next_messages=lambda api, last_event_id: api.sprints.list_sprint_stream_messages(
                sprint_id,
                limit=STREAM_BATCH_LIMIT,
                after_event_id=last_event_id,
            ),
        )

    @router.post("/sprints/{sprint_id}/move")
    def move_sprint(sprint_id: str, body: SprintMove = Depends(body_as(SprintMove))) -> dict[str, Any]:
        return with_api(lambda api: api.sprints.move_sprint(sprint_id, direction=body.direction))

    @router.post("/sprints/{sprint_id}/send-back")
    def send_back_sprint(sprint_id: str, data: dict[str, Any] = Depends(read_json_body)) -> dict[str, Any]:
        """A person sends the sprint back from the gate it waits at (its ``deny``), with a note."""

        note = data.get("note")
        return with_api(lambda api: api.sprints.send_back_sprint(sprint_id, note=str(note) if note else None))

    @router.delete("/sprints/{sprint_id}")
    def delete_sprint(sprint_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.sprints.delete_sprint(sprint_id))

    @router.patch("/sprints/{sprint_id}")
    def patch_sprint(sprint_id: str, data: dict[str, Any] = Depends(read_json_body)) -> dict[str, Any]:
        if "status" in data:
            target_status = data["status"]
            pass_over = data.get("pass_over") or []
            if not isinstance(pass_over, list) or not all(isinstance(name, str) for name in pass_over):
                raise HTTPException(status_code=400, detail="pass_over is a list of checks' step names.")
            note = data.get("note")
            return with_api(
                lambda api: api.sprints.transition_sprint(
                    sprint_id,
                    target_status=str(target_status),
                    pass_over=tuple(pass_over),
                    note=str(note) if note else None,
                )
            )
        field_updates = {k: v for k, v in data.items()}
        return with_api(lambda api: api.sprints.update_sprint_fields(sprint_id, updates=field_updates))

    return router
