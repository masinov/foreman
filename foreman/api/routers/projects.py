"""Projects, their settings and policy, and the views across them:
the workspace, what waits for a person, and milestones."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from ...services.sprints import STREAM_BATCH_LIMIT

from ..streaming import event_stream_response
from ..schemas import ProjectCreate, body_as
from ..context import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    ApiContext,
    split_values,
    read_json_body,
)


def build_router(ctx: ApiContext) -> APIRouter:
    """Return the routes for this resource, bound to one dashboard's context."""

    router = APIRouter()
    with_api = ctx.with_api

    @router.get("/projects")
    def list_projects() -> dict[str, Any]:
        return with_api(lambda api: api.projects.list_projects())

    @router.post("/projects")
    def create_project(body: ProjectCreate = Depends(body_as(ProjectCreate))) -> dict[str, Any]:
        return with_api(
            lambda api: api.projects.create_project(
                name=body.name,
                repo_path=body.repo_path,
                workflow_id=body.workflow_id,
            )
        )

    @router.get("/projects/{project_id}")
    def get_project(project_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.projects.get_project(project_id))

    @router.get("/projects/{project_id}/settings")
    def get_project_settings(project_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.projects.get_project_settings(project_id))

    @router.get("/projects/{project_id}/workflow")
    def get_project_workflow(project_id: str) -> dict[str, Any]:
        return with_api(lambda api: api.definitions.get_project_workflow(project_id))

    @router.get("/workflows")
    def list_workflows() -> dict[str, Any]:
        return with_api(lambda api: api.definitions.list_workflows())

    @router.get("/projects/{project_id}/policy")
    def get_project_policy(project_id: str, task_id: str | None = None) -> dict[str, Any]:
        return with_api(lambda api: api.projects.get_project_policy(project_id, task_id=task_id))

    @router.get("/projects/{project_id}/outcomes")
    def get_project_outcomes(project_id: str, sprint: str | None = None) -> dict[str, Any]:
        """How well the project's agents do, for the project or one sprint (ADR-0034)."""
        return with_api(lambda api: api.outcomes.numbers(project_id, sprint_id=sprint))

    @router.patch("/projects/{project_id}/settings")
    def update_project_settings(project_id: str, data: dict[str, Any] = Depends(read_json_body)) -> dict[str, Any]:
        return with_api(
            lambda api: api.projects.update_project_settings(project_id, updates=data)
        )

    @router.get("/projects/{project_id}/stream")
    # Not async: its check reads the database, so it runs on a worker thread.
    def stream_project_events(
        project_id: str,
        request: Request,
        after: str | None = None,
    ) -> StreamingResponse:
        """Follow every event of a project, across its sprints and tasks.

        Without a cursor the stream starts with the most recent events, then
        continues live. ``after`` or ``Last-Event-ID`` resumes after an event.
        """

        with_api(lambda api: api.projects.get_project(project_id))
        return event_stream_response(
            ctx,
            request,
            after=after,
            next_messages=lambda api, last_event_id: api.sprints.list_project_stream_messages(
                project_id,
                limit=STREAM_BATCH_LIMIT,
                after_event_id=last_event_id,
            ),
        )


    @router.get("/workspace")
    def get_workspace() -> dict[str, Any]:
        return with_api(lambda api: api.workspace.get_workspace())

    @router.get("/needs-you")
    def list_needs_you(
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return with_api(lambda api: api.workspace.list_needs_you(limit=limit, offset=offset))

    @router.get("/projects/{project_id}/needs-you")
    def list_project_needs_you(
        project_id: str,
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return with_api(
            lambda api: api.workspace.list_needs_you(project_id=project_id, limit=limit, offset=offset)
        )

    @router.get("/activity")
    def list_activity(
        part: list[str] = Query(default=[]),
        by: str | None = None,
        q: str | None = None,
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
        count: bool = True,
    ) -> dict[str, Any]:
        """What happened in every project and who did it, newest first."""
        return with_api(
            lambda api: api.activity.list_activity(
                parts=split_values(part), by=by, query=q, limit=limit, offset=offset, count=count
            )
        )

    @router.get("/projects/{project_id}/activity")
    def list_project_activity(
        project_id: str,
        part: list[str] = Query(default=[]),
        by: str | None = None,
        q: str | None = None,
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """What happened in one project and who did it, newest first."""
        return with_api(
            lambda api: api.activity.list_activity(
                project_id=project_id, parts=split_values(part), by=by, query=q, limit=limit, offset=offset
            )
        )

    @router.get("/projects/{project_id}/activity/who")
    def list_project_actors(project_id: str) -> dict[str, Any]:
        """Everyone who did something in the project, whom its activity can be asked for."""
        return with_api(lambda api: api.activity.list_actors(project_id))

    @router.get("/machines")
    def list_machines() -> dict[str, Any]:
        """This server and its workers, with the steps each runs now."""
        return with_api(lambda api: api.machines.list_machines())

    @router.get("/projects/{project_id}/machines")
    def list_project_machines(project_id: str) -> dict[str, Any]:
        """The machines that may run the project's steps, with those they run now."""
        return with_api(lambda api: api.machines.list_machines(project_id))

    @router.get("/projects/{project_id}/default-branch")
    def get_default_branch(project_id: str) -> dict[str, Any]:
        """Whether the default branch passes its tests, where Foreman knows it."""
        return with_api(lambda api: api.default_branch.get_default_branch(project_id))

    @router.get("/spend")
    def get_spend(since: list[str] = Query(default=[])) -> dict[str, Any]:
        """What the steps that ended since each moment cost, in every project."""
        return with_api(lambda api: api.workspace.spend_since(since))

    @router.get("/milestones")
    def list_milestones(
        kind: list[str] = Query(default=[]),
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        kinds = split_values(kind)
        return with_api(
            lambda api: api.workspace.list_milestones(kinds=kinds, limit=limit, offset=offset)
        )

    @router.get("/projects/{project_id}/milestones")
    def list_project_milestones(
        project_id: str,
        kind: list[str] = Query(default=[]),
        limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        kinds = split_values(kind)
        return with_api(
            lambda api: api.workspace.list_milestones(
                project_id=project_id, kinds=kinds, limit=limit, offset=offset
            )
        )

    return router
